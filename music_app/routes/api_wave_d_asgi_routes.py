from __future__ import annotations

from music_app.services.app_logging import log_caught_off_event_loop
from music_app.services.log_history import HistoryScope, history_scope_for_request

import asyncio
import base64
import binascii
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import partial
import hashlib
from hashlib import sha256
import json
import logging
import re
from pathlib import Path
from threading import Event
from time import perf_counter
from uuid import UUID, uuid4
from urllib.parse import urlencode

from concurrent.futures import TimeoutError as FutureTimeoutError
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from music_app.routes.api_cover_helpers import (
    apply_cover_path_for_tracks,
    persist_cover_selection_for_tracks,
    publish_ordered_cover_selection_for_tracks,
    serialize_ordered_cover_selection_for_read,
    clear_completed_cover_lookup_tasks,
    list_cover_lookup_task_summaries,
    mark_cover_lookup_notifications_action_taken_for_track_paths,
    mark_cover_lookup_task_notification_action_taken,
)
from music_app.services import state as state_service
from music_app.services.cache import (
    run_cover_mutation_for_config, persist_ordered_cover_selection_for_config,
    load_cover_selections_for_config,
)
from music_app.services.edit_tag_timings import collect_persistence_stages, persistence_lap
from music_app.services.cover_mutation import CoverMutationFinalizationError, CoverMutationCommitUncertainError
from music_app.services import artbox_same_picture
from music_app.services import user_cover_choice
from music_app.services.chosen_cover_files import absent_cover_path
from music_app.services.app_logging import log_app_event, log_app_message
from music_app.services.app_copy import names_kept_copy
from music_app.services.album_cover_candidate_snapshots_postgres import (
    AlbumCoverCandidateSnapshotRepository,
)
from music_app.services.album_identity_lineage_postgres import (
    AlbumIdentityLineageRepository,
)
from music_app.services.cover_state import (
    active_cover_path_for_track_paths as active_cover_path_for_track_paths_in_state,
    apply_authoritative_local_cover_fallback,
    find_albums_by_track_paths as find_albums_by_track_paths_in_state,
    resolve_authoritative_album_track_paths,
    saved_remote_cover_payload,
    serialize_cover_candidate_snapshot,
    serialize_cover_gallery_payload,
)
from music_app.services.cover_lookup_runtime import (
    queue_cover_lookup_save_remote_task,
    CoverLookupFinishingError,
    REMOTE_COVER_PREVIEW_EDGE,
    cached_remote_cover_image,
    fetch_remote_cover_bytes,
    merge_lookup_matches,
    pending_album_cover_saves,
    queue_cover_lookup_task,
    remember_remote_cover_image,
    remote_cover_card_preview,
)
from music_app.services.cover_lookup_tasks import (
    bind_cover_lookup_task_to_album,
    is_terminal_cover_lookup_task,
    STALE_COVER_LOOKUP_TIMEOUT,
    COVER_LOOKUP_ALREADY_FINISHED,
    cancel_cover_lookup_task_payload,
    count_cover_lookup_task_notifications,
    cover_lookup_result,
    cover_lookup_task_id_for_generation,
    read_cover_lookup_task,
    create_cover_lookup_task,
    load_cover_lookup_task_summary_page,
    serialize_cover_lookup_task_payload,
    update_cover_lookup_task,
)
from music_app.services.cover_lookup_notifications import load_cover_lookup_notification
from music_app.services.local_cover_provenance import record_local_cover_provenance
from music_app.services.cover_provider_cache import cover_cache_writable
from music_app.services.cover_manual_links import add_manual_cover_candidates_from_urls
from music_app.services.client_surfaces import client_surface_from_request
from music_app.services.cover_refresh_runtime import (
    cancel_cover_refresh_status,
    start_manual_cover_refresh_request,
)
from music_app.services.current_actor_asgi import current_actor_from_request
from music_app.services.cover_workflow import (
    CoverAlbumContext,
    DeletedCoverCopy,
    _atomic_replace_file_bytes,
    begin_local_image_promotion,
    begin_prepared_remote_cover_promotion,
    cover_revision_for_path,
    prepare_pasted_cover_bytes,
    prepare_remote_cover_bytes_for_authoritative_write,
    prepare_local_cover_image,
    decode_image_bytes,
    delete_local_cover_effect,
    delete_selected_cover_and_its_copy,
    complete_local_image_promotion,
    ranked_local_cover_candidates,
    resolve_album_context,
    resolve_album_write_root_from_track_paths,
    restore_deleted_cover_copy,
    rollback_local_image_promotion,
    run_serialized_cover_selection,
    validate_local_cover_source,
    validate_local_cover_sources,
    write_new_cover_file,
)
from music_app.services.album_cover_candidate_publisher import sanitize_persisted_candidate_snapshot
from music_app.services.cover_judgment_postgres import ask_for_cover_check, with_cover_check
from music_app.services.cover_lookup_jobs import build_cover_lookup_job_contract
from music_app.services.cover_provider_candidates import (
    DISPLAY_ONLY_REMOTE_SOURCES,
    is_provider_lookup_match,
    is_remote_cover_candidate_selectable,
)
from music_app.services.custom_collection_artwork_postgres import (
    CustomCollectionArtworkRepository,
)
from music_app.services.covers import image_dimensions, is_squareish_cover, score_image
from music_app.services.ordered_cover_references import OrderedCoverSelectionConflict
from music_app.services.ordered_cover_selection import InvalidOrderedCoverSelection, current_cover_token, validate_save_request
from music_app.services.policy import ResourceScope
from music_app.services.policy_asgi import require_action
from music_app.services.scan_cache_persistence import select_scan_cache_adapter
from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
from music_app.services.musicbrainz_correction_display import corrected_names, project_correction_display
from music_app.services.save_tasks import (
    latest_structural_tag_edit_destination,
    structural_tag_edit_resource_keys,
)
from music_app.services.user_cover_save import plan_user_cover_file, save_user_cover_file


router = APIRouter()
LOGGER = logging.getLogger(__name__)
_STRUCTURAL_RECONCILIATION_LOOKBACK_SECONDS = 30.0

JsonDict = dict[str, object]
ResponseValue = JsonDict | tuple[JsonDict, int]


def _app_config(request: Request):
    return request.app.state.config


def _app_logger(request: Request):
    return getattr(request.app.state, "logger", None) or LOGGER


def _log_local_cover_persistence_event(config, logger, message: str, **fields) -> None:
    try:
        log_app_event(
            config,
            logger,
            message,
            history=True,
            **fields,
        )
    except Exception:
        # Operational history is evidence, not part of the cover persistence transaction.
        return


def _authoritative_local_cover_album_payload(
    album: Mapping[str, object],
    cover_path,
    cover_revision: str,
) -> JsonDict:
    remote_fields = (
        "remote_cover_url",
        "remote_cover_thumbnail_url",
        "remote_cover_source",
        "remote_cover_source_label",
        "remote_cover_album_url",
        "remote_cover_width",
        "remote_cover_height",
    )
    authoritative_album = dict(album)
    authoritative_album["cover_path"] = str(cover_path)
    authoritative_album["cover_revision"] = cover_revision
    authoritative_album["cover_selection_origin"] = "user"
    authoritative_album["cover_selection_provenance"] = "explicit"
    width, height = image_dimensions(cover_path)
    authoritative_album["local_cover_width"] = width or None
    authoritative_album["local_cover_height"] = height or None
    # The Album Details header alert follows the saved art, like Problematic Files.
    authoritative_album["poor_art_quality"] = bool(width and height and (width < 600 or height < 600))
    for field in remote_fields:
        authoritative_album[field] = None
    authoritative_tracks: list[JsonDict] = []
    for track in list(album.get("tracks") or []):
        if not isinstance(track, Mapping):
            continue
        authoritative_track = dict(track)
        authoritative_track["cover_path"] = str(cover_path)
        authoritative_track["cover_revision"] = cover_revision
        authoritative_track["local_cover_width"] = width or None
        authoritative_track["local_cover_height"] = height or None
        for field in remote_fields:
            authoritative_track[field] = None
        authoritative_tracks.append(authoritative_track)
    authoritative_album["tracks"] = authoritative_tracks
    return authoritative_album


def _library_state(request: Request) -> dict[str, object]:
    return getattr(request.app.state, "library_state", {}) or {}


async def _json_payload(request: Request) -> JsonDict | None:
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    return payload if isinstance(payload, dict) else None


def _json_response(value: ResponseValue) -> JSONResponse:
    if isinstance(value, tuple):
        payload, status_code = value
        return JSONResponse(payload, status_code=status_code)
    return JSONResponse(value)


def _invalid_payload_response(error: str = "Invalid payload", status_code: int = 400) -> tuple[JsonDict, int]:
    return {"ok": False, "error": error}, status_code


def _custom_collection_artwork_payload(row: Mapping[str, object] | None) -> JsonDict | None:
    if not row:
        return None
    name = str(row.get("collection_name") or "").strip()
    revision = int(row.get("revision") or 0)
    return {
        "collection_name": name,
        "revision": revision,
        "content_sha256": str(row.get("content_sha256") or ""),
        "width": int(row.get("width") or 0),
        "height": int(row.get("height") or 0),
        "filename": str(row.get("filename") or "collection-cover.jpg"),
        "updated_at": str(row.get("updated_at") or ""),
        "image_url": "/api/custom-collections/artwork/image?" + urlencode({
            "collection_name": name,
            "revision": revision,
        }),
    }


def _custom_collection_scope(request: Request) -> tuple[int, int]:
    actor = request.state.current_actor
    library_id = int(actor.current_library_id or 0)
    account_id = int(actor.account_id or 0)
    if library_id <= 0 or account_id <= 0:
        raise HTTPException(status_code=403, detail="Current library access is required.")
    return library_id, account_id


@router.get("/api/custom-collections/artwork")
async def custom_collection_artwork_read(request: Request) -> JSONResponse:
    library_id, _account_id = _custom_collection_scope(request)
    collection_name = str(request.query_params.get("collection_name") or "").strip()
    try:
        artwork = await run_in_threadpool(
            CustomCollectionArtworkRepository(_app_config(request)).load,
            library_id=library_id,
            collection_name=collection_name,
        )
    except ValueError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 400))
    return JSONResponse({"ok": True, "artwork": _custom_collection_artwork_payload(artwork)})


@router.get("/api/custom-collections/artwork/image")
async def custom_collection_artwork_image(request: Request) -> Response:
    library_id, _account_id = _custom_collection_scope(request)
    collection_name = str(request.query_params.get("collection_name") or "").strip()
    requested_revision = str(request.query_params.get("revision") or "").strip()
    try:
        artwork = await run_in_threadpool(
            CustomCollectionArtworkRepository(_app_config(request)).load_image,
            library_id=library_id,
            collection_name=collection_name,
        )
    except ValueError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 400))
    if not artwork or (requested_revision and requested_revision != str(artwork.get("revision") or "")):
        return _json_response(({"ok": False, "error": "Collection artwork was not found."}, 404))
    return Response(
        content=bytes(artwork["image_bytes"]),
        media_type="image/jpeg",
        headers={
            "Cache-Control": "private, max-age=31536000, immutable",
            "ETag": f'"{str(artwork.get("content_sha256") or "")}"',
        },
    )


@router.post("/api/custom-collections/artwork")
async def custom_collection_artwork_save(request: Request) -> JSONResponse:
    library_id, account_id = _custom_collection_scope(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    collection_name = str(payload.get("collection_name") or "").strip()
    try:
        image_bytes = prepare_pasted_cover_bytes(str(payload.get("data_url") or ""))
        decoded = decode_image_bytes(image_bytes)
        if decoded is None:
            raise ValueError("Collection artwork could not be decoded.")
        image, width, height = decoded
        image.close()
        artwork = await run_in_threadpool(
            CustomCollectionArtworkRepository(_app_config(request)).save,
            library_id=library_id,
            collection_name=collection_name,
            account_id=account_id,
            image_bytes=image_bytes,
            content_sha256=sha256(image_bytes).hexdigest(),
            width=width,
            height=height,
            filename=Path(str(payload.get("filename") or "collection-cover.jpg")).name,
        )
    except ValueError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 400))
    return JSONResponse({"ok": True, "artwork": _custom_collection_artwork_payload(artwork)})


@router.delete("/api/custom-collections/artwork")
async def custom_collection_artwork_delete(request: Request) -> JSONResponse:
    library_id, _account_id = _custom_collection_scope(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    try:
        deleted = await run_in_threadpool(
            CustomCollectionArtworkRepository(_app_config(request)).delete,
            library_id=library_id,
            collection_name=str(payload.get("collection_name") or "").strip(),
        )
    except ValueError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 400))
    return JSONResponse({"ok": True, "deleted": deleted})


@router.post("/api/custom-collections/artwork/extract")
async def custom_collection_artwork_extract(request: Request) -> JSONResponse:
    _library_id, _account_id = _custom_collection_scope(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    collection_name = str(payload.get("collection_name") or "").strip()
    urls = [str(url).strip() for url in list(payload.get("urls") or [])[:8] if str(url).strip()]
    if not collection_name or not urls:
        return _json_response(({"ok": False, "error": "Collection name and link are required."}, 400))
    config = _app_config(request)
    try:
        matches = await run_in_threadpool(
            add_manual_cover_candidates_from_urls,
            urls,
            target_artist="",
            target_album=collection_name,
            target_edition=None,
            target_year=None,
            user_agent=str(config["MUSICBRAINZ_USER_AGENT"]),
        )
    except ValueError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 400))
    allowed = ("id", "url", "thumbnail_url", "source", "source_label", "width", "height")
    candidates = [
        {key: match[key] for key in allowed if key in match}
        for match in list(matches or [])[:8]
        if isinstance(match, Mapping) and str(match.get("url") or "").strip()
    ]
    return JSONResponse({"ok": True, "candidates": candidates})


@router.post("/api/custom-collections/artwork/remote")
async def custom_collection_artwork_remote_save(request: Request) -> JSONResponse:
    library_id, account_id = _custom_collection_scope(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    collection_name = str(payload.get("collection_name") or "").strip()
    remote_url = str(payload.get("url") or "").strip()
    if not collection_name or not remote_url:
        return _json_response(({"ok": False, "error": "Collection name and image link are required."}, 400))
    config = _app_config(request)
    try:
        raw_bytes, _mime_type = await run_in_threadpool(
            fetch_remote_cover_bytes,
            remote_url,
            config=config,
            user_agent=str(config["MUSICBRAINZ_USER_AGENT"]),
        )
        image_bytes = prepare_remote_cover_bytes_for_authoritative_write(raw_bytes or b"")
        decoded = decode_image_bytes(image_bytes or b"")
        if not image_bytes or decoded is None:
            raise ValueError("Remote collection artwork could not be decoded.")
        image, width, height = decoded
        image.close()
        artwork = await run_in_threadpool(
            CustomCollectionArtworkRepository(config).save,
            library_id=library_id,
            collection_name=collection_name,
            account_id=account_id,
            image_bytes=image_bytes,
            content_sha256=sha256(image_bytes).hexdigest(),
            width=width,
            height=height,
            filename="collection-cover.jpg",
        )
    except ValueError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 400))
    return JSONResponse({"ok": True, "artwork": _custom_collection_artwork_payload(artwork)})


def _task_not_found_response(task_name: str) -> tuple[JsonDict, int]:
    return _invalid_payload_response(f"{task_name} not found", 404)


def _require_album_payload(payload: Mapping[str, object] | None) -> tuple[JsonDict | None, tuple[JsonDict, int] | None]:
    album = payload.get("album") if isinstance(payload, Mapping) else None
    if not isinstance(album, dict):
        return None, _invalid_payload_response("Invalid album payload")
    return album, None


def _album_track_paths(album: Mapping[str, object] | None) -> set[str]:
    tracks = album.get("tracks", []) if isinstance(album, Mapping) else []
    return {
        str(track.get("path") or "")
        for track in tracks
        if isinstance(track, Mapping) and str(track.get("path") or "")
    }


def _album_with_context_tracks(album: Mapping[str, object]) -> JsonDict:
    normalized_album = dict(album)
    if _album_track_paths(normalized_album):
        return normalized_album
    gallery_list_block = normalized_album.get("gallery_list_block")
    if not isinstance(gallery_list_block, Mapping):
        return normalized_album
    track_rows = gallery_list_block.get("track_rows")
    if isinstance(track_rows, list):
        normalized_album["tracks"] = track_rows
    return normalized_album


async def _album_with_its_own_tracks_for_kept_copy_tokens(request: Request, album: JsonDict) -> JsonDict:
    """A page shown from the copy kept on the device (a slow or unreachable server) names every track by that
    copy's token, which no file answers to. The album it names by id is read with its own tracks instead: only an
    album of the library the reader is in, and only while it has as many tracks as the kept page shows (an album
    split or joined since is another one)."""
    paths = _album_track_paths(_album_with_context_tracks(album))
    album_id = _album_id(album)
    if album_id is None or not paths or not all(names_kept_copy(path) for path in paths):
        return album
    try:
        context = await run_in_threadpool(
            AlbumCoverCandidateSnapshotRepository(_app_config(request)).resolve_album_track_context,
            album_id=album_id, album_key=None)
    except Exception:
        return album
    if (not isinstance(context, Mapping) or context.get("album_id") != album_id
            or type(context.get("library_id")) is not int
            or context["library_id"] != (await current_actor_from_request(request)).current_library_id
            or len(context.get("track_paths") or ()) != len(paths)):
        return album
    return {**album, "tracks": [{"path": path} for path in context["track_paths"]]}


def _resolve_distributed_album_context(
    config: Mapping[str, object],
    album: Mapping[str, object],
) -> CoverAlbumContext | None:
    track_paths = _album_track_paths(album)
    if len(track_paths) < 2:
        return None
    album_root = resolve_album_write_root_from_track_paths(config, track_paths)
    if album_root is None:
        return None
    # One validated physical source owns file writes; the logical album keeps all tracks.
    return CoverAlbumContext(
        album_root=album_root,
        track_paths=track_paths,
    )


def _resolve_album_or_distributed_context(
    config: Mapping[str, object],
    album: Mapping[str, object],
) -> CoverAlbumContext | None:
    # Owner (11-16): an album whose tracks sit in part folders ("Р§Р°СЃС‚СЊ 1".."Р§Р°СЃС‚СЊ 4") is still one album.
    return resolve_album_context(config, album) or _resolve_distributed_album_context(config, album)


async def _resolve_album_payload_context(
    config: Mapping[str, object],
    album: Mapping[str, object],
    *,
    fallback_track_paths: set[str] | None = None,
    task_scoped: bool = False,
    indexed_gallery: bool = False,
):
    normalized_album = _album_with_context_tracks(album)
    normalized_album.pop("_cover_lookup_task_scoped_context", None)
    async def resolve_context(*, distributed=False):
        inventory = config.get("_LOCAL_COVER_INVENTORY") if indexed_gallery else None
        if inventory is not None:
            from music_app.services.cover_workflow import CoverAlbumContext
            paths = _album_track_paths(normalized_album)
            root = await run_in_threadpool(inventory.repository.root_for_tracks, paths)
            return CoverAlbumContext(root, paths) if paths else None
        # Resolving reads the filesystem; it runs off the event loop.
        if distributed:
            return await run_in_threadpool(_resolve_album_or_distributed_context, config, normalized_album)
        return await run_in_threadpool(resolve_album_context, config, normalized_album)

    repository = AlbumCoverCandidateSnapshotRepository(config)
    fallback_paths = {
        str(path or "").strip()
        for path in (fallback_track_paths or set())
        if str(path or "").strip()
    }
    album_key = str(
        normalized_album.get("_persisted_album_key")
        or normalized_album.get("key")
        or normalized_album.get("album_ref")
        or ""
    ).strip().casefold()
    if (
        (album_key == "unknown artist::" or task_scoped)
        and fallback_paths
        and fallback_paths < _album_track_paths(normalized_album)
    ):
        normalized_album.pop("id", None)
        normalized_album.pop("album_id", None)
        normalized_album["tracks"] = [
            {"path": path} for path in sorted(fallback_paths)
        ]
        normalized_album["_cover_lookup_task_scoped_context"] = True
    resolved_context = await resolve_context()
    if resolved_context is not None:
        if task_scoped and fallback_paths:
            album_id = _album_id(normalized_album)
            lineage_album_key = str(
                normalized_album.get("_persisted_album_key")
                or normalized_album.get("key")
                or normalized_album.get("album_ref")
                or ""
            ).strip() or None
            if album_id is not None or lineage_album_key is not None:
                try:
                    lineage = await run_in_threadpool(
                        AlbumIdentityLineageRepository(config).resolve,
                        album_id=album_id,
                        album_key=lineage_album_key,
                        track_paths=fallback_paths,
                    )
                except (RuntimeError, OSError):
                    return normalized_album, None
                if lineage["status"] == "split":
                    normalized_album["_identity_split_choices"] = lineage["choices"]
                    return normalized_album, None
                current_album = lineage.get("album")
                if lineage["status"] == "current" and isinstance(current_album, Mapping):
                    normalized_album.update(current_album)
                    normalized_album["id"] = current_album.get("album_id")
                    normalized_album["key"] = current_album.get("album_key")
                if lineage["status"] == "resolved" and isinstance(
                    current_album, Mapping
                ):
                    normalized_album.update(current_album)
                    normalized_album["id"] = current_album.get("album_id")
                    normalized_album["key"] = current_album.get("album_key")
                    normalized_album["tracks"] = []
                    try:
                        track_context = await run_in_threadpool(
                            repository.resolve_album_track_context,
                            album_id=current_album.get("album_id"),
                            album_key=current_album.get("album_key"),
                        )
                    except Exception:
                        return normalized_album, None
                    if not isinstance(track_context, Mapping):
                        return normalized_album, None
                    normalized_album["id"] = track_context.get("album_id")
                    normalized_album["album_id"] = track_context.get("album_id")
                    normalized_album["key"] = track_context.get("album_key")
                    normalized_album["tracks"] = [
                        {"path": path}
                        for path in list(track_context.get("track_paths") or [])
                        if str(path or "").strip()
                    ]
                    return normalized_album, (
                        await resolve_context(distributed=True)
                    )
        return normalized_album, resolved_context
    if fallback_paths and not _album_track_paths(normalized_album):
        album_id = await run_in_threadpool(
            repository.resolve_album_id_for_track_paths,
            track_paths=fallback_paths,
        )
        if album_id is not None:
            track_context = await run_in_threadpool(
                repository.resolve_album_track_context,
                album_id=album_id,
                album_key=None,
            )
            if isinstance(track_context, Mapping):
                context_paths = {
                    str(path or "").strip()
                    for path in list(track_context.get("track_paths") or [])
                    if str(path or "").strip()
                }
                if (
                    (
                        str(track_context.get("album_key") or "").strip().casefold()
                        == "unknown artist::"
                        or task_scoped
                    )
                    and fallback_paths < context_paths
                ):
                    normalized_album.pop("id", None)
                    normalized_album.pop("album_id", None)
                    normalized_album["tracks"] = [
                        {"path": path} for path in sorted(fallback_paths)
                    ]
                    normalized_album["_cover_lookup_task_scoped_context"] = True
                    resolved_context = (
                        await resolve_context(distributed=True)
                    )
                    if resolved_context is not None:
                        return normalized_album, resolved_context
                normalized_album["id"] = track_context.get("album_id")
                normalized_album["album_id"] = track_context.get("album_id")
                normalized_album["key"] = track_context.get("album_key")
                normalized_album["tracks"] = [
                    {"path": path}
                    for path in list(track_context.get("track_paths") or [])
                    if str(path or "").strip()
                ]
                # The saved payload's name and artist are history; the current album's identity labels the lookup.
                try:
                    lineage = await run_in_threadpool(
                        AlbumIdentityLineageRepository(config).resolve,
                        album_id=normalized_album["album_id"],
                        album_key=normalized_album["key"],
                        track_paths=fallback_paths,
                    )
                except Exception:  # Only the labels depend on it; the saved ones stay.
                    lineage = {}
                current_album = lineage.get("album")
                # An in-place rename records a transition from the album's previous key, so the lineage
                # reaches this same live album as "resolved"; its labels are current either way.
                if (lineage.get("status") in {"current", "resolved"} and isinstance(current_album, Mapping)
                        and current_album.get("album_id") == normalized_album["album_id"]):
                    normalized_album.update({
                        key: current_album[key] for key in ("name", "album_artist", "year") if key in current_album
                    })
                resolved_context = (
                    await resolve_context(distributed=True)
                )
                if resolved_context is not None:
                    return normalized_album, resolved_context
    album_id = _album_id(normalized_album)
    album_key = str(
        normalized_album.get("_persisted_album_key")
        or normalized_album.get("key")
        or normalized_album.get("album_ref")
        or ""
    ).strip() or None
    if album_id is not None or album_key is not None:
        track_context = await run_in_threadpool(
            repository.resolve_album_track_context,
            album_id=album_id,
            album_key=album_key,
        )
        if isinstance(track_context, Mapping):
            normalized_album["id"] = track_context.get("album_id")
            normalized_album["album_id"] = track_context.get("album_id")
            normalized_album["key"] = track_context.get("album_key")
            normalized_album["tracks"] = [
                {"path": path}
                for path in list(track_context.get("track_paths") or [])
                if str(path or "").strip()
            ]
    resolved_context = (
        await resolve_context(distributed=True)
    )
    if resolved_context is not None:
        return normalized_album, resolved_context

    album_id = _album_id(normalized_album)
    if album_id is None and album_key is None:
        return normalized_album, None
    try:
        lineage = await run_in_threadpool(
            AlbumIdentityLineageRepository(config).resolve,
            album_id=album_id,
            album_key=album_key,
            track_paths=fallback_paths,
        )
    except (RuntimeError, OSError):
        return normalized_album, None
    if lineage["status"] == "split":
        normalized_album["_identity_split_choices"] = lineage["choices"]
        return normalized_album, None
    current_album = lineage.get("album")
    if not isinstance(current_album, Mapping):
        return normalized_album, None
    track_context = await run_in_threadpool(
        repository.resolve_album_track_context,
        album_id=current_album.get("album_id"),
        album_key=current_album.get("album_key"),
    )
    if not isinstance(track_context, Mapping):
        return normalized_album, None
    normalized_album["id"] = track_context.get("album_id")
    normalized_album["album_id"] = track_context.get("album_id")
    normalized_album["key"] = track_context.get("album_key")
    normalized_album["tracks"] = [
        {"path": path}
        for path in list(track_context.get("track_paths") or [])
        if str(path or "").strip()
    ]
    return normalized_album, (
        await resolve_context(distributed=True)
    )


def _require_album_track_paths(
    album: Mapping[str, object] | None,
    *,
    error_message: str = "Album does not contain any tracks",
) -> tuple[set[str] | None, tuple[JsonDict, int] | None]:
    track_paths = _album_track_paths(album)
    if not track_paths:
        return None, _invalid_payload_response(error_message)
    return track_paths, None


def _clean_string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item or "").strip() for item in value if str(item or "").strip()]


# Owner (2026-11-18): a folder the index had never listed answered "not listed yet", and the page asked again a
# second later. The request waits briefly for the worker's foreground listing instead; it never reads the folder.
# A folder being re-indexed still answers at once with its previous listing. The worker wakes the request when it
# finishes, so the wait costs one read before and one after each wake, not a database poll (freeze guard BI-05).
_UNLISTED_INVENTORY_WAIT_SECONDS = 1.5
# FTC-COVERS-019: Save answers before its worker downloads, writes and selects the cover, and a save from a fresh
# lookup is an internal task the page never polls. A lookup reopened at once waits for the album's queued saves,
# at most this long, so it never shows the selection a save replaces. Off the event loop; no poll.
_QUEUED_COVER_SAVE_WAIT_SECONDS = 10.0


async def _gallery_local_inventory(inventory_worker, album_root, track_paths: set[str]):
    started = perf_counter()
    # 6.5 (FTC-COVERS-019P): passive per-request diagnostics of the waits below, with no paths, at DEBUG.
    waits = {
        "folder_known": album_root is not None, "queue_at_request": inventory_worker.queue_depth(),
        "context_wait": "not_needed", "listing_wait": "not_needed",
    }
    try:
        return await _wait_for_gallery_local_inventory(inventory_worker, album_root, track_paths, started, waits)
    finally:
        log_app_message(
            LOGGER, "cover_lookup_local_inventory_wait", level="debug",
            total_ms=round((perf_counter() - started) * 1000), **waits,
        )


async def _wait_for_gallery_local_inventory(inventory_worker, album_root, track_paths, started, waits):
    deadline = started + _UNLISTED_INVENTORY_WAIT_SECONDS
    # Taken before the first read, so a folder the worker finishes while this request reads still wakes it.
    since = inventory_worker.finished_ticket()
    repository = inventory_worker.repository
    if album_root is None:
        context = await run_in_threadpool(inventory_worker.request_context, track_paths) or {}
        album_root = Path(context["root_path"]) if context.get("root_path") else None
        if album_root is None and not context.get("error"):
            waits["context_wait"] = await run_in_threadpool(
                inventory_worker.wait_for_context, track_paths, since, deadline - perf_counter()
            )
            album_root = await run_in_threadpool(repository.root_for_tracks, track_paths)
        if album_root is None:
            return None, {"available": False, "complete": False, "error": context.get("error")}
    else:
        # The stored answer is shown at once; resolving it again is queued in memory, with no wait or read here.
        inventory_worker.recheck_context(track_paths)
    inventory = await run_in_threadpool(repository.get, album_root)
    if not inventory or not inventory.get("complete"):
        await run_in_threadpool(inventory_worker.request, album_root)
    elif inventory.get("unsigned"):
        # Owner 2026-12-08: the stored listing answers now; its images are signed in the background, once.
        await run_in_threadpool(inventory_worker.request_picture_signatures, album_root)
    # Only this folder's own finish ends a wait. One that still left it unlisted (a newer change raced the
    # listing) waits again from a fresh count, until the same deadline: one read after each wake, no poll.
    while not (inventory or {}).get("available") and not (inventory or {}).get("error"):
        remaining = deadline - perf_counter()
        if remaining <= 0:
            break
        waits["listing_wait"] = await run_in_threadpool(inventory_worker.wait_for_listing, album_root, since, remaining)
        since = inventory_worker.finished_ticket()
        inventory = await run_in_threadpool(repository.get, album_root)
        if (waits["listing_wait"] or {}).get("outcome") == "deadline":
            break
    return album_root, inventory or {"available": False, "complete": False}


async def _serialize_cover_gallery_from_asgi(
    request: Request,
    album_root,
    track_paths: set[str],
    task_id: str = "",
    candidate_snapshot: Mapping[str, object] | None = None,
    task_payload: Mapping[str, object] | None = None,
    *,
    refresh_persisted_cover_state: bool = False,
    include_local: bool = True,
) -> dict[str, object]:
    config = _app_config(request)
    library_file_cache = _library_state(request).get("file_cache", {}) or {}
    # The gallery reads only the selected tracks' entries, never the library cache.
    file_cache = {path: library_file_cache[path] for path in track_paths if path in library_file_cache}
    paths_to_load = track_paths if refresh_persisted_cover_state else track_paths - set(file_cache)
    if paths_to_load and str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip():
        from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

        file_cache.update(await run_in_threadpool(
            PostgresLibraryBrowseRepository(config).build_cover_state_entries_by_paths,
            paths_to_load,
        ))
    serialized_task_payload = serialize_cover_lookup_task_payload(
        dict(task_payload) if isinstance(task_payload, Mapping)
        else cover_lookup_result(task_id) if task_id
        else {},
        include_retained_candidates=True,
    )
    if serialized_task_payload:
        # The caller already holds its album; the task's stored album and track paths only slow the answer.
        serialized_task_payload = {
            key: value for key, value in serialized_task_payload.items()
            if key not in {"album_payload", "track_paths"}
        }
    local_inventory = None
    inventory_worker = getattr(request.app.state, "local_cover_inventory", None)
    if include_local and inventory_worker is not None:
        album_root, local_inventory = await _gallery_local_inventory(inventory_worker, album_root, track_paths)
    return await run_in_threadpool(
        serialize_cover_gallery_payload,
        album_root=album_root,
        track_paths=track_paths,
        file_cache=file_cache,
        image_extensions=set(config["IMAGE_EXTENSIONS"]),
        image_dimensions=image_dimensions,
        is_squareish_cover=is_squareish_cover,
        task_payload=serialized_task_payload,
        candidate_snapshot=candidate_snapshot,
        include_local=include_local,
        local_inventory=local_inventory,
    )


async def _update_cover_listing_after_write(request: Request, album_root, track_paths, *, removed=None) -> None:
    """After a committed write the inventory worker lists the album's folders again; a failure only delays it."""
    inventory = getattr(request.app.state, "local_cover_inventory", None)
    if inventory is None:
        return
    try:
        if removed is not None:
            await run_in_threadpool(inventory.remove_path, removed)
        await run_in_threadpool(inventory.invalidate_paths, set(track_paths))
    except Exception as error:
        await log_caught_off_event_loop(
            LOGGER.exception, "Could not refresh local artwork inventory after a committed cover write.", error=error)


def _album_id(album: Mapping[str, object]) -> int | None:
    raw_album_id = album.get("album_id", album.get("id"))
    try:
        album_id = int(raw_album_id)
    except (TypeError, ValueError):
        return None
    return album_id if album_id > 0 else None


def _candidate_snapshot_read_failure(diagnostic: str) -> dict[str, object]:
    return {
        "candidates": [],
        "search_kind": None,
        "status": None,
        "revision": 0,
        "best_candidate_id": None,
        "automatic_improvement_revision": 0,
        "seen_automatic_improvement_revision": 0,
        "diagnostic": diagnostic,
    }


def _resolved_snapshot_album_context(
    config: Mapping[str, object],
    album: Mapping[str, object],
    track_paths: set[str],
) -> tuple[
    AlbumCoverCandidateSnapshotRepository | None,
    int | None,
    tuple[JsonDict, int] | None,
]:
    repository = AlbumCoverCandidateSnapshotRepository(config)
    try:
        resolved_album_id = repository.resolve_album_id_for_track_paths(
            track_paths=track_paths
        )
    except Exception:
        return None, None, (
            {"ok": False, "error": "Album identity could not be resolved"},
            503,
        )
    supplied_album_id = _album_id(album)
    if resolved_album_id is not None and supplied_album_id not in (None, resolved_album_id):
        # A save that re-keyed the album retires the id an open card still names (owner, 2026-12-09): when that
        # album holds no current track, the card's tracks are the current album's and the album adopts its identity.
        try:
            current_key = repository.current_album_key_replacing(
                stale_album_id=supplied_album_id, album_id=resolved_album_id,
            )
        except Exception:
            current_key = None
        if current_key is not None and isinstance(album, dict):
            album.update(id=resolved_album_id, album_id=resolved_album_id, key=current_key)
            supplied_album_id = resolved_album_id
    if resolved_album_id is None or (
        supplied_album_id is not None and supplied_album_id != resolved_album_id
    ):
        return None, None, (
            {
                "ok": False,
                "error": "Album identity does not match the resolved track inventory",
            },
            409,
        )
    return repository, resolved_album_id, None


def _adopt_current_album_identity(
    repository: AlbumCoverCandidateSnapshotRepository,
    album: dict[str, object],
    album_id: int | None,
) -> None:
    """Names an album the page knew only by its own key (a release it built for a split before the server
    listed it) by the id its tracks resolved to and that album's current key. Owner (2026-12-11): Album
    Details, opened from the lookup's header, otherwise asked for a key no album has."""
    if album_id is None:
        return
    try:
        context = repository.resolve_album_track_context(album_id=album_id, album_key=None)
    except Exception:
        return
    current_key = str((context or {}).get("album_key") or "").strip()
    if current_key:
        album.update(id=album_id, album_id=album_id, key=current_key)


def _task_matches_album_context(
    task_payload: Mapping[str, object],
    *,
    track_paths: set[str],
    album_id: int | None = None,
    album_key: str | None = None,
) -> bool:
    task_track_paths = _cover_lookup_task_track_paths(task_payload)
    task_album = task_payload.get("album_payload")
    if (
        album_id is not None
        and isinstance(task_album, Mapping)
        and _album_id(task_album) == album_id
    ):
        return True
    task_album_key = (
        str(
            task_album.get("_persisted_album_key")
            or task_album.get("key")
            or task_album.get("album_ref")
            or ""
        ).strip().casefold()
        if isinstance(task_album, Mapping)
        else ""
    )
    if (
        task_album_key
        and task_album_key == str(album_key or "").strip().casefold()
        and track_paths
        and track_paths <= task_track_paths
    ):
        return True
    if task_track_paths and task_track_paths <= track_paths:
        return True
    if task_track_paths & track_paths:
        return False
    return False


def _cover_lookup_task_track_paths(
    task_payload: Mapping[str, object],
) -> set[str]:
    task_track_paths = {
        str(path or "").strip()
        for path in list(task_payload.get("track_paths") or [])
        if str(path or "").strip()
    }
    task_album = task_payload.get("album_payload")
    if not task_track_paths and isinstance(task_album, Mapping):
        task_track_paths = _album_track_paths(task_album)
    return task_track_paths


async def _cover_lookup_album_split_response(
    config: Mapping[str, object],
    task_track_paths: set[str],
    lineage_choices: object = None,
) -> tuple[JsonDict, int] | None:
    # Only a lookup notification for the previous identity asks; without one the
    # gallery already shows every release the split produced.
    if not task_track_paths:
        return None
    return await _cover_lookup_lineage_split_response(config, lineage_choices) or await _cover_lookup_track_split_response(
        config, task_track_paths,
    )


async def _cover_lookup_lineage_split_response(
    config: Mapping[str, object], lineage_choices: object,
) -> tuple[JsonDict, int] | None:
    if isinstance(lineage_choices, list) and len(lineage_choices) > 1:
        current_releases = [
            {
                **dict(choice),
                "identity_resolution": "album_split_choice",
                "key": str(choice.get("album_key") or choice.get("key") or "").strip(),
            }
            for choice in lineage_choices
            if isinstance(choice, Mapping)
        ]
        if len(current_releases) > 1:
            await run_in_threadpool(project_correction_display, config, current_releases)
            return (
                {
                    "ok": False,
                    "error": "This album was split—choose the current release",
                    "resolution_kind": "album_split",
                    "current_releases": current_releases,
                },
                409,
            )
    return None


async def _cover_lookup_track_split_response(
    config: Mapping[str, object],
    task_track_paths: set[str],
    release_track_paths: dict[int, set[str]] | None = None,
) -> tuple[JsonDict, int] | None:
    """The split of a task's tracks into current releases, or None. Fills ``release_track_paths`` with each
    release's own task tracks."""
    if len(task_track_paths) < 2:
        return None
    try:
        albums = await run_in_threadpool(
            PostgresLibraryBrowseRepository(config).build_album_payloads_by_track_paths,
            task_track_paths,
        )
    except Exception:
        return None
    current_releases: list[dict[str, object]] = []
    covered_paths: set[str] = set()
    seen_album_ids: set[int] = set()
    # A task track no album lists any more (a missing file the split left unsaved, then dropped by the library)
    # belongs to no release, so the split is judged on the task tracks the library still has.
    library_task_paths = task_track_paths & {
        path for album in albums if isinstance(album, Mapping) for path in _album_track_paths(album)
    }
    split_albums = [
        album
        for album in albums
        if isinstance(album, Mapping) and not _album_track_paths(album) - task_track_paths
    ]
    unidentified = [
        album
        for album in split_albums
        if _album_id(album) is None and _album_track_paths(album) & task_track_paths
    ]
    resolved_ids: list[int | None] = []
    if unidentified:
        try:
            resolved_ids = await run_in_threadpool(
                AlbumCoverCandidateSnapshotRepository(config).resolve_album_ids_for_track_path_sets,
                [_album_track_paths(album) & task_track_paths for album in unidentified],
            )
        except Exception:
            resolved_ids = []
    resolved_by_album = {id(album): album_id for album, album_id in zip(unidentified, resolved_ids)}
    for album in split_albums:
        album_paths = _album_track_paths(album)
        matching_paths = album_paths & task_track_paths
        album_id = _album_id(album)
        if album_id is None:
            album_id = resolved_by_album.get(id(album))
        album_name = str(album.get("name") or album.get("album") or "").strip()
        if (
            album_id is None
            or not matching_paths
            or not album_name
        ):
            continue
        covered_paths.update(matching_paths)
        if release_track_paths is not None:
            release_track_paths.setdefault(album_id, set()).update(matching_paths)
        if album_id in seen_album_ids:
            continue
        seen_album_ids.add(album_id)
        current_releases.append(
            {
                "album_id": album_id,
                "identity_resolution": "album_split_choice",
                "key": str(album.get("key") or album.get("album_ref") or "").strip(),
                "album_artist": str(album.get("album_artist") or album.get("artist") or "").strip(),
                "name": album_name,
                "year": album.get("year") or "",
                "edition": str(album.get("edition") or album.get("edition_name") or "").strip(),
                "track_count": len(album_paths),
            }
        )
    if len(current_releases) < 2 or covered_paths != library_task_paths:
        return None
    await run_in_threadpool(project_correction_display, config, current_releases)
    return (
        {
            "ok": False,
            "error": "This album was split—choose the current release",
            "resolution_kind": "album_split",
            "current_releases": current_releases,
        },
        409,
    )


def _is_valid_split_choice(
    album: Mapping[str, object],
    split_response: tuple[JsonDict, int] | None,
    album_id: int | None,
) -> bool:
    if (
        split_response is None
        or album_id is None
        or album.get("identity_resolution") != "album_split_choice"
    ):
        return False
    payload, _status = split_response
    return any(
        isinstance(release, Mapping) and _album_id(release) == album_id
        for release in list(payload.get("current_releases") or [])
    )


def _retained_prior_run_match(task_payload: Mapping[str, object], candidate_id: str) -> dict[str, object] | None:
    """The card a reused task kept from its earlier, finished run (its retained prefix), or None."""
    matches = task_payload.get("possible_matches")
    retained_count = task_payload.get("retained_candidate_count")
    if not isinstance(matches, list) or not isinstance(retained_count, int):
        return None
    return next(
        (dict(item) for item in matches[:retained_count]
         if isinstance(item, Mapping) and str(item.get("id") or "") == candidate_id),
        None,
    )


def _same_cover_lookup_generation(left: object, right: object) -> bool:
    left_text = str(left or "").strip()
    right_text = str(right or "").strip()
    if left_text == right_text:
        return bool(left_text)
    try:
        return UUID(left_text) == UUID(right_text)
    except ValueError:
        return False


@router.get("/utilities/cover-lookup/tasks/counts")
async def utilities_cover_lookup_task_counts(request: Request) -> JSONResponse:
    counts = await run_in_threadpool(
        count_cover_lookup_task_notifications,
        config=_app_config(request),
    )
    return JSONResponse({"ok": True, **counts})


@router.get("/utilities/cover-lookup/tasks")
async def utilities_cover_lookup_tasks(
    request: Request,
    limit: int | None = None,
    cursor: str | None = None,
    active_only: bool | None = None,
    task_ids: str | None = None,
) -> JSONResponse:
    config = _app_config(request)
    if limit is None and cursor is None and active_only is None and task_ids is None:
        tasks = await run_in_threadpool(list_cover_lookup_task_summaries, config=config)
        return JSONResponse({"ok": True, "tasks": tasks})
    tracked_task_ids = tuple(dict.fromkeys(
        item.strip() for item in str(task_ids or "").split(",") if item.strip()
    ))
    if len(tracked_task_ids) > 60 or any(len(task_id) > 200 for task_id in tracked_task_ids):
        return JSONResponse(
            {"ok": False, "error": "Invalid cover lookup notification task IDs"},
            status_code=400,
        )
    try:
        page_kwargs = {
            "config": config,
            "limit": max(1, min(limit or 50, 50)),
            "cursor": cursor,
            "active_only": active_only is True,
        }
        if tracked_task_ids:
            page_kwargs["task_ids"] = tracked_task_ids
        page = await run_in_threadpool(
            load_cover_lookup_task_summary_page,
            **page_kwargs,
        )
    except ValueError:
        return JSONResponse(
            {"ok": False, "error": "Invalid cover lookup notification cursor"},
            status_code=400,
        )
    counts = page["counts"]
    return JSONResponse(
        {
            "ok": True,
            "tasks": page["items"],
            "next_cursor": page["next_cursor"],
            "total_count": counts["total_count"],
            "active_count": counts["active_count"],
            "finished_count": counts["finished_count"],
            "membership_revision": counts["membership_revision"],
        }
    )


@router.post("/utilities/cover-lookup/tasks/clear-completed")
async def utilities_cover_lookup_tasks_clear_completed(request: Request) -> JSONResponse:
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    return await run_in_threadpool(_utilities_cover_lookup_tasks_clear_completed_response, request, payload)


def _utilities_cover_lookup_tasks_clear_completed_response(request: Request, payload: JsonDict) -> JSONResponse:
    raw_task_ids = payload.get("task_ids") if isinstance(payload, dict) else None
    task_ids = _clean_string_list(raw_task_ids) if isinstance(raw_task_ids, list) else None
    config = _app_config(request)
    removed_count = clear_completed_cover_lookup_tasks(
        task_ids,
        config=config,
        actioned_only=True,
    )
    return JSONResponse(
        {
            "ok": True,
            "removed_count": removed_count,
            "tasks": list_cover_lookup_task_summaries(config=config),
        }
    )


@router.post("/utilities/cover-lookup/task/{task_id}/clear")
def utilities_cover_lookup_task_clear(request: Request, task_id: str) -> JSONResponse:
    normalized_id = str(task_id or "").strip()
    if not normalized_id:
        return _json_response(_task_not_found_response("Lookup task"))
    config = _app_config(request)
    removed_count = clear_completed_cover_lookup_tasks([normalized_id], config=config)
    if removed_count <= 0:
        return _json_response(_task_not_found_response("Lookup task"))
    return JSONResponse(
        {
            "ok": True,
            "removed_count": removed_count,
            "tasks": list_cover_lookup_task_summaries(config=config),
        }
    )


@router.post("/utilities/cover-lookup/task/{task_id}/mark-action-taken")
def utilities_cover_lookup_task_mark_action_taken(request: Request, task_id: str) -> JSONResponse:
    normalized_id = str(task_id or "").strip()
    if not normalized_id:
        return _json_response(_task_not_found_response("Lookup task"))
    config = _app_config(request)
    task = mark_cover_lookup_task_notification_action_taken(normalized_id, config=config)
    if task is None:
        return _json_response(_task_not_found_response("Lookup task"))
    return JSONResponse({"ok": True, "task": task, "tasks": list_cover_lookup_task_summaries(config=config)})


@router.post("/utilities/cover-lookup/gallery")
async def utilities_cover_lookup_gallery(request: Request) -> JSONResponse:
    config = _app_config(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    album, album_error = _require_album_payload(payload)
    if album_error is not None:
        return _json_response(album_error)
    album = await _album_with_its_own_tracks_for_kept_copy_tokens(request, album)
    task_id = str(payload.get("task_id") or "").strip()
    task_payload = await run_in_threadpool(read_cover_lookup_task, task_id, config=config)
    task_track_paths = _cover_lookup_task_track_paths(task_payload)
    # UI-5: an opening from a notification waits for this answer, so its split read runs beside the album
    # resolution instead of after it.
    split_release_track_paths: dict[int, set[str]] = {}
    track_split = (
        asyncio.ensure_future(
            _cover_lookup_track_split_response(config, task_track_paths, split_release_track_paths)
        )
        if task_track_paths else None
    )

    async def split_response_for(resolved_album: Mapping[str, object]) -> tuple[JsonDict, int] | None:
        if track_split is None:
            return None
        lineage_split = await _cover_lookup_lineage_split_response(config, resolved_album.get("_identity_split_choices"))
        return lineage_split or await track_split

    chosen_release_id = _album_id(album) if album.get("identity_resolution") == "album_split_choice" else None
    if track_split is not None and chosen_release_id is not None:
        # Owner (2026-12-11): the page's own record of the release that kept the album's id still lists every
        # pre-split track, so a chosen release is named by its own tracks, as the split found them.
        await track_split
        chosen_paths = split_release_track_paths.get(chosen_release_id)
        if chosen_paths:
            album = {**album, "tracks": [{"path": path} for path in sorted(chosen_paths)]}
    album, album_context = await _resolve_album_payload_context(
        config,
        album,
        fallback_track_paths=task_track_paths,
        task_scoped=bool(task_track_paths)
        and album.get("identity_resolution") != "album_split_choice",
        indexed_gallery=True,
    )
    if album_context is None:
        split_response = await split_response_for(album)
        if split_response is not None:
            return _json_response(split_response)
        return _json_response(({"ok": False, "error": "Album root could not be resolved"}, 400))
    repository, album_id, identity_error = await run_in_threadpool(
        _resolved_snapshot_album_context,
        config,
        album,
        album_context.track_paths,
    )
    if identity_error is not None:
        split_response = await split_response_for(album)
        if split_response is not None:
            return _json_response(split_response)
        return _json_response(identity_error)
    task_matches = bool(task_payload) and _task_matches_album_context(
        task_payload,
        track_paths=album_context.track_paths,
        album_id=album_id,
        album_key=str(album.get("key") or album.get("album_ref") or ""),
    )
    # UI-5 (owner, 11-10): opened from its notification right after a split, the request still carries the
    # whole pre-split album (the task's own tracks), so a split is checked even when no track looks missing.
    split_response = await split_response_for(album)
    valid_split_choice = _is_valid_split_choice(album, split_response, album_id)
    if split_response is not None and not valid_split_choice:
        return _json_response(split_response)
    if task_payload and not valid_split_choice and not task_matches:
        return _json_response(
            ({"ok": False, "error": "Lookup task does not belong to this album"}, 409)
        )
    candidate_snapshot = cover_check = None
    if not album.get("_cover_lookup_task_scoped_context"):
        try:
            candidate_snapshot = await run_in_threadpool(
                repository.get_for_album_context,
                album_id=int(album_id),
                # A writing app ends a generation its search left running (a restart), so it never reads "running" forever.
                finish_stale_before=(
                    datetime.now(timezone.utc) - STALE_COVER_LOOKUP_TIMEOUT if cover_cache_writable(config) else None
                ),
            )
        except Exception:
            candidate_snapshot = _candidate_snapshot_read_failure(
                "candidate_snapshot_read_failed"
            )
        if (
            task_id
            and isinstance(candidate_snapshot, Mapping)
            and not _same_cover_lookup_generation(
                candidate_snapshot.get("search_generation"),
                (task_payload or {}).get("search_generation") or task_id,
            )
        ):
            candidate_snapshot = None
        candidate_snapshot, cover_check = await run_in_threadpool(
            with_cover_check, config, int(album_id), candidate_snapshot)
        cover_check = _as_this_server_checks(request, cover_check)
    if queued_saves := pending_album_cover_saves(album_context.album_root):
        await asyncio.wait(
            [asyncio.wrap_future(save) for save in queued_saves], timeout=_QUEUED_COVER_SAVE_WAIT_SECONDS,
        )
    gallery = await _serialize_cover_gallery_from_asgi(
            request,
            album_context.album_root,
            album_context.track_paths,
            task_id,
            candidate_snapshot,
            task_payload,
            refresh_persisted_cover_state=True,
            include_local=payload.get("include_local") is not False,
    )
    gallery["cover_check"] = cover_check
    if _album_id(album) is None:
        await run_in_threadpool(_adopt_current_album_identity, repository, album, album_id)
    gallery["album"] = {key: album[key] for key in (
        "id", "album_id", "key", "name", "album_artist", "year", "edition", "type", "tracks",
    ) if key in album}
    # The page may hold names from before a correction or its Undo.
    corrected = await run_in_threadpool(corrected_names, config, [album_id])
    if corrected is not None:
        gallery["album"] |= {"display_title": None, "display_year": None, "artist_corrected": False, **corrected.get(int(album_id), {})}
    if valid_split_choice:
        # The chosen release owns the notification from now on (owner, 2026-12-11), on this page and any other.
        await run_in_threadpool(
            bind_cover_lookup_task_to_album,
            task_id,
            {**gallery["album"], "tracks": [{"path": path} for path in sorted(album_context.track_paths)]},
            album_context.track_paths,
            config=config,
        )
    # This is an identity/track-path context, not hydrated Album Details.
    gallery["album"]["preview_only"] = True
    return JSONResponse(gallery)


@router.post("/utilities/cover-lookup/gallery/listing-version")
async def utilities_cover_lookup_gallery_listing_version(request: Request) -> JSONResponse:
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    inventory = getattr(request.app.state, "local_cover_inventory", None)
    track_paths = _album_track_paths(payload.get("album"))
    version = None
    if inventory is not None and track_paths:
        version = await run_in_threadpool(inventory.repository.listing_version, track_paths)
    return JSONResponse({"version": version})


def _cover_check_needs_update(request: Request) -> bool:
    """Whether the cover check found, when it started, that this database lacks a migration it reads (the log names it)."""
    return getattr(request.app.state, "cover_check_needs_migration", None) is not None


def _as_this_server_checks(request: Request, cover_check: dict[str, object] | None) -> dict[str, object] | None:
    """An album's cover state for Cover Look Up, with no "Check cover" offered where the request would be refused."""
    if cover_check is not None and _cover_check_needs_update(request):
        return {**cover_check, "can_check": False}
    return cover_check


@router.post("/utilities/cover-lookup/check")
async def utilities_cover_lookup_check(request: Request) -> JSONResponse:
    """"Check cover": one album goes first in line for the cover check."""
    if _cover_check_needs_update(request):
        return _json_response(({"ok": False, "error": "Covers cannot be checked: this server's database needs an update."}, 409))
    config = _app_config(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    album, album_error = _require_album_payload(payload)
    if album_error is not None:
        return _json_response(album_error)
    # The database tells which album these files are; the folder is the check's own to look at.
    track_paths, track_error = _require_album_track_paths(album)
    if track_error is not None:
        return _json_response(track_error)

    def ask() -> tuple[JsonDict, int]:
        _repository, album_id, identity_error = _resolved_snapshot_album_context(config, album or {}, track_paths or set())
        if identity_error is not None:
            return identity_error
        if not ask_for_cover_check(config, int(album_id)):
            return {"ok": False, "error": "This cover is not checked: you chose no cover, or cover checks are off."}, 409
        return {"ok": True}, 200

    return _json_response(await run_in_threadpool(ask))


@router.get("/utilities/cover-lookup/changes")
async def utilities_cover_lookup_changes(request: Request, before: int | None = None, limit: int = 50) -> JSONResponse:
    """A page of the covers the app changed by itself in the current library, newest first, for the list of applied
    changes: each with its album's names, what was done and why, when, until when Undo is offered and how the change
    ended. ``before``: the page before's ``next_before``. For the library's owner, as the Edits Queue's own lists. No
    path of a file is told."""
    from music_app.routes.musicbrainz_enrichment_asgi import _require_current_library_owner
    from music_app.services.cover_changes import PAGE_LIMIT, applied_cover_changes

    actor = await _require_current_library_owner(request)
    if not 1 <= limit <= PAGE_LIMIT or (before is not None and before < 1):
        return JSONResponse({"detail": "Invalid page."}, status_code=400)
    try:
        page = await run_in_threadpool(
            applied_cover_changes, _app_config(request), int(actor.current_library_id), before=before, limit=limit)
    except Exception:
        return JSONResponse({"detail": "The cover changes are temporarily unavailable."}, status_code=503)
    return JSONResponse(page)


@router.post("/utilities/cover-lookup/gallery/mark-seen")
async def utilities_cover_lookup_gallery_mark_seen(request: Request) -> JSONResponse:
    config = _app_config(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    album, album_error = _require_album_payload(payload)
    if album_error is not None:
        return _json_response(album_error)
    album, album_context = await _resolve_album_payload_context(config, album or {})
    if album_context is None:
        return _json_response(
            ({"ok": False, "error": "Album root could not be resolved"}, 400)
        )
    return await run_in_threadpool(_utilities_cover_lookup_gallery_mark_seen_response, album, config, album_context)


def _utilities_cover_lookup_gallery_mark_seen_response(
    album: JsonDict | None,
    config: dict[str, object],
    album_context: CoverAlbumContext,
) -> JSONResponse:
    album_id = _album_id(album or {})
    repository, album_id, identity_error = _resolved_snapshot_album_context(
        config,
        album or {},
        album_context.track_paths,
    )
    if identity_error is not None:
        return _json_response(identity_error)
    try:
        candidate_snapshot = repository.mark_seen(album_id=album_id)
    except Exception:
        try:
            candidate_snapshot = repository.get_for_album_context(
                album_id=album_id,
            )
        except Exception:
            candidate_snapshot = None
        failed_snapshot = dict(
            candidate_snapshot
            or _candidate_snapshot_read_failure("mark_seen_failed")
        )
        failed_snapshot["diagnostic"] = "mark_seen_failed"
        gallery_snapshot = serialize_cover_candidate_snapshot(failed_snapshot)
        return JSONResponse(
            {"ok": False, "candidate_snapshot": gallery_snapshot},
            status_code=503,
        )

    gallery_snapshot = serialize_cover_candidate_snapshot(candidate_snapshot)
    return JSONResponse({"ok": True, "candidate_snapshot": gallery_snapshot})


@router.post("/utilities/cover-lookup/start")
async def utilities_cover_lookup_start(request: Request) -> JSONResponse:
    history_scope = await history_scope_for_request(request, required=False)
    config = _app_config(request)
    logger = _app_logger(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    album, album_error = _require_album_payload(payload)
    if album_error is not None:
        return _json_response(album_error)
    manual_urls = _clean_string_list(payload.get("manual_urls"))
    if manual_urls and client_surface_from_request(request) == "tv":
        return _json_response(({"ok": False, "error": "Manual cover links are unavailable on TV."}, 403))
    task_id = str(payload.get("task_id") or "").strip()
    task_payload = await run_in_threadpool(read_cover_lookup_task, task_id, config=config)
    queued_album = album or {}
    requested_track_paths = (
        _album_track_paths(album)
        or _cover_lookup_task_track_paths(task_payload)
    )
    album_context = await run_in_threadpool(_resolve_album_or_distributed_context, config, queued_album)
    if task_payload:
        queued_album, album_context = await _resolve_album_payload_context(
            config,
            queued_album,
            fallback_track_paths=requested_track_paths,
        )
        if album_context is None:
            split_response = await _cover_lookup_album_split_response(
                config,
                _cover_lookup_task_track_paths(task_payload),
                (album or {}).get("_identity_split_choices"),
            )
            if split_response is not None:
                return _json_response(split_response)
            return _json_response(
                ({"ok": False, "error": "Album does not contain any tracks"}, 400)
            )
        if not _task_matches_album_context(
            task_payload,
            track_paths=album_context.track_paths,
            album_id=_album_id(queued_album),
            album_key=str(
                queued_album.get("key") or queued_album.get("album_ref") or ""
            ),
        ):
            split_response = await _cover_lookup_album_split_response(
                config,
                _cover_lookup_task_track_paths(task_payload),
                (album or {}).get("_identity_split_choices"),
            )
            if not _is_valid_split_choice(
                queued_album,
                split_response,
                _album_id(queued_album),
            ):
                return _json_response(
                    ({"ok": False, "error": "Lookup task does not belong to this album"}, 409)
                )
        requested_track_paths = album_context.track_paths
    elif not requested_track_paths:
        queued_album, album_context = await _resolve_album_payload_context(config, queued_album)
        if album_context is not None:
            requested_track_paths = album_context.track_paths
    if album_context is None and not requested_track_paths:
        return _json_response(
            ({"ok": False, "error": "Album does not contain any tracks"}, 400)
        )
    reservation_resource_keys = await run_in_threadpool(
        structural_tag_edit_resource_keys,
        str((album or {}).get("key") or (album or {}).get("album_ref") or ""),
        requested_track_paths,
    )
    reconciliation_started_at = (
        perf_counter() - _STRUCTURAL_RECONCILIATION_LOOKBACK_SECONDS
    )
    def prepare_cover_lookup(
        current_album: dict[str, object],
        current_track_paths: set[str],
        cancel_event: Event,
    ) -> tuple[dict[str, object], set[str]]:
        # Owner (11-16): a cover search never waits for a tag edit on the album. It searches with the
        # album's stored record as it is now; a tag save in progress has nothing to do with the search.
        del cancel_event
        prepared_album = current_album
        album_context = _resolve_album_or_distributed_context(config, prepared_album)
        album_id = _album_id(prepared_album)
        repository = PostgresLibraryBrowseRepository(config)
        if album_id is not None:
            reconciliation = latest_structural_tag_edit_destination(
                reservation_resource_keys,
                completed_after_monotonic=reconciliation_started_at,
            )
            destination_album_id = int(
                (reconciliation or {}).get("destination_album_id") or 0
            )
            refreshed_album = repository.build_album_detail_payload_by_id(
                destination_album_id or album_id
            )
            if refreshed_album is not None:
                prepared_album = _album_with_context_tracks(refreshed_album)
                album_context = _resolve_album_or_distributed_context(config, prepared_album)
            elif destination_album_id > 0:
                album_context = None
        if album_context is None and current_track_paths:
            current_albums = repository.build_album_payloads_by_track_paths(
                current_track_paths
            )
            for refreshed_album in current_albums:
                candidate = _album_with_context_tracks(refreshed_album)
                candidate_context = _resolve_album_or_distributed_context(config, candidate)
                if (
                    candidate_context is not None
                    and current_track_paths <= candidate_context.track_paths
                ):
                    prepared_album = project_correction_display(config, candidate)
                    album_context = candidate_context
                    break
        if album_context is None:
            raise ValueError("Album does not contain any tracks")
        return prepared_album, album_context.track_paths

    try:
        task_id = await run_in_threadpool(
            queue_cover_lookup_task,
            queued_album,
            requested_track_paths,
            manual_urls,
            config=config,
            logger=logger,
            user_agent=str(config["MUSICBRAINZ_USER_AGENT"]),
            preferred_task_id=task_id,
            allow_preferred_path_rebind=bool(task_payload),
            prepare=prepare_cover_lookup,
        )
    except CoverLookupFinishingError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 409))
    await run_in_threadpool(
        log_app_event,
        config,
        logger,
        "Cover lookup task queued",
        level="info",
        task_id=task_id,
        artist=str(queued_album.get("album_artist") or ""),
        album=str(queued_album.get("name") or queued_album.get("album") or ""),
        year=queued_album.get("year"),
        edition=str(queued_album.get("edition") or ""),
     history_scope=history_scope)
    return JSONResponse(
        {
            "ok": True,
            "task": serialize_cover_lookup_task_payload(await run_in_threadpool(
                read_cover_lookup_task, task_id, config=config,
            )),
        }
    )


@router.post("/utilities/cover-lookup/task/{task_id}/cancel")
def utilities_cover_lookup_cancel(request: Request, task_id: str) -> JSONResponse:
    outcome, task_payload = cancel_cover_lookup_task_payload(task_id, config=_app_config(request))
    if task_payload is None:
        return _json_response(_task_not_found_response("Lookup task"))
    if outcome == COVER_LOOKUP_ALREADY_FINISHED:
        # Nothing was canceled: the search ended first, and the task is shown as it ended.
        return JSONResponse(
            {"ok": False, "code": "cover_lookup_task_finished", "error": "This search had already finished.",
             "task": task_payload},
            status_code=409,
        )
    return JSONResponse({"ok": True, "task": task_payload})


def _ordered_cover_selection_conflict_response() -> JSONResponse:
    return _json_response(({
        "ok": False,
        "code": "ordered_cover_selection_conflict",
        "error": "Reload this album and use the full cover selection to change its artwork.",
    }, 409))


async def _legacy_cover_mutation_preflight(config, track_paths, *, deleting_source_path=None):
    return await _cover_selection_preflight(
        select_scan_cache_adapter(config).assert_legacy_cover_mutation_allowed,
        track_paths=track_paths, deleting_source_path=deleting_source_path,
    )


async def _cover_selection_preflight(check, **arguments):
    try:
        await run_in_threadpool(check, **arguments)
    except OrderedCoverSelectionConflict:
        return _ordered_cover_selection_conflict_response()
    except ValueError:
        return _json_response(({"ok": False, "error": "Album cover selection could not be resolved."}, 409))
    except Exception:
        return _json_response(({"ok": False, "error": "Album cover selection is unavailable. Try again."}, 503))
    return None



async def _legacy_cover_save_preflight(config, track_paths):
    """The ordered-selection guard for the single-cover saves; only Postgres holds ordered selections.

    Saving one cover replaces a saved selection of at most one cover, as on main (owner, 2026-12-05);
    a stack of two or three covers still changes only through its own ordered Save.
    """
    if not str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip():
        return None
    return await _cover_selection_preflight(
        select_scan_cache_adapter(config).prepare_single_cover_save, track_paths=track_paths,
    )


async def _demote_single_ordered_cover_selection(config, track_paths):
    """A saved selection of at most one cover gives way to a single-cover save; a 2-3 cover stack never does."""
    if not str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip():
        return None
    try:
        await run_in_threadpool(
            select_scan_cache_adapter(config).demote_single_ordered_cover_selection, track_paths=track_paths,
        )
    except Exception:
        return _json_response(({"ok": False, "error": "Album cover selection is unavailable. Try again."}, 503))
    return None

@router.get("/albums/{album_ref}/selected-covers")
async def albums_selected_covers_read(request: Request, album_ref: str) -> JSONResponse:
    """Read current saved references under the existing editor-gallery policy."""
    await require_action("library.covers.lookup", refresh_actor=True)(request)
    if (len(album_ref) > 19 or not album_ref.isascii() or not album_ref.isdecimal()
            or not 0 < int(album_ref) < 2**63):
        return JSONResponse({"ok": False, "error": "Album was not found."}, status_code=404)
    album_id = int(album_ref)
    config = _app_config(request)
    resource = ResourceScope("album", str(album_id))
    try:
        context = await run_in_threadpool(
            AlbumCoverCandidateSnapshotRepository(config).resolve_album_track_context,
            album_id=album_id, album_key=None,
        )
        if (not context or context.get("album_id") != album_id
                or type(context.get("library_id")) is not int
                or context["library_id"] != request.state.current_actor.current_library_id):
            return JSONResponse({"ok": False, "error": "Album was not found."}, status_code=404)
        library_id = context["library_id"]
        await require_action("library.covers.lookup", library_id=library_id, resource=resource)(request)
        selections = await run_in_threadpool(load_cover_selections_for_config, config, {album_id})
        if album_id not in selections:
            return JSONResponse({"ok": False, "error": "Album was not found."}, status_code=404)
        await require_action("library.covers.lookup", library_id=library_id,
                             resource=resource, refresh_actor=True)(request)
        if request.state.current_actor.current_library_id != library_id:
            raise HTTPException(status_code=403, detail="Action not permitted.")
        remote_read = True
        try:
            await require_action("library.covers.remote.read", library_id=library_id, resource=resource)(request)
        except HTTPException as exc:
            if exc.status_code != 403:
                raise
            remote_read = False
        selection = selections[album_id]
        references = await run_in_threadpool(
            serialize_ordered_cover_selection_for_read, config, set(context["track_paths"]),
            selection, remote_read=remote_read,
        )
        primary_token = current_cover_token(
            album_id=album_id, library_id=library_id,
            cover_path=selection.get("selected_cover_path"), metadata=selection,
        )
    except HTTPException:
        raise
    except Exception:
        return JSONResponse({"ok": False, "error": "Cover selection is temporarily unavailable."}, status_code=503)
    # A local source leaves as `candidate_cover_path`, which the cover reference boundary
    # publishes as `candidate_cover_ref`; the client never receives the path itself.
    references = [
        {**{key: value for key, value in item.items() if key != "path"}, "candidate_cover_path": item["path"]}
        if item.get("kind") == "local" and item.get("path") else item
        for item in references
    ]
    return JSONResponse({
        "ok": True, "album_ref": str(album_id), "selected_covers": references,
        "selected_covers_revision": selection.get("selected_covers_revision", 0),
        **({"current_cover_token": primary_token} if primary_token is not None else {}),
    }, headers={"Cache-Control": "private, no-store"})


@router.put("/albums/{album_ref}/selected-covers")
async def albums_selected_covers_save(request: Request, album_ref: str) -> JSONResponse:
    """Remember existing source references without copying or fetching artwork."""
    await require_action("library.covers.write", refresh_actor=True)(request)
    if client_surface_from_request(request) == "tv":
        return JSONResponse({"ok": False, "error": "Ordered cover selection is unavailable on TV."}, status_code=403)
    if (len(album_ref) > 19 or not album_ref.isascii() or not album_ref.isdecimal()
            or not 0 < int(album_ref) < 2**63):
        return JSONResponse({"ok": False, "error": "Album was not found."}, status_code=404)
    album_id = int(album_ref)
    payload = await _json_payload(request)
    if (not isinstance(payload, dict)
            or not {"expected_revision", "mutation_id", "references"} <= set(payload)
            or not set(payload) <= {"expected_revision", "mutation_id", "references", "lookup_task_id"}):
        return JSONResponse({"ok": False, "error": "A revision, mutation ID and ordered references are required."}, status_code=422)
    # The Cover Look Up notification this choice answers, when it was opened from one.
    lookup_task_id = payload.pop("lookup_task_id", "")
    if not isinstance(lookup_task_id, str):
        return JSONResponse({"ok": False, "error": "A revision, mutation ID and ordered references are required."}, status_code=422)
    lookup_task_id = lookup_task_id.strip()
    # A local source arrives as the `candidate_cover_ref` the lookup published; the cover reference
    # boundary has already resolved it to `candidate_cover_path` (null when it names no visible file).
    if isinstance(payload["references"], list):
        payload["references"] = [
            {"kind": "local", "path": item["candidate_cover_path"]}
            if isinstance(item, dict) and item.get("kind") == "local" and set(item) == {"kind", "candidate_cover_path"}
            else item
            for item in payload["references"]
        ]
    try:
        validate_save_request(expected_album_id=album_id, **payload)
    except ValueError:
        return JSONResponse({"ok": False, "error": "Select up to three valid cover references (or none) with a revision and mutation UUID."}, status_code=422)

    config = _app_config(request)
    library_state = _library_state(request)
    resource = ResourceScope("album", str(album_id))
    remote_read = any(item.get("kind") == "remote" for item in payload["references"])
    try:
        context = await run_in_threadpool(
            AlbumCoverCandidateSnapshotRepository(config).resolve_album_track_context,
            album_id=album_id, album_key=None,
        )
        if (not context or context.get("album_id") != album_id
                or type(context.get("library_id")) is not int
                or context["library_id"] != request.state.current_actor.current_library_id):
            return JSONResponse({"ok": False, "error": "Album was not found."}, status_code=404)
        library_id = context["library_id"]

        async def authorize_current_selection():
            # Refresh again after waiting for source/database locks. A cached
            # actor from the start of a long request is not commit authority.
            await require_action("library.covers.write", library_id=library_id,
                                 resource=resource, refresh_actor=True)(request)
            if request.state.current_actor.current_library_id != library_id:
                raise HTTPException(status_code=403, detail="Action not permitted.")
            if remote_read:
                await require_action("library.covers.remote.read", library_id=library_id,
                                     resource=resource)(request)

        await authorize_current_selection()
        loop = asyncio.get_running_loop()
        track_paths = set(context["track_paths"])
        if remote_read and lookup_task_id:
            payload["references"] = await run_in_threadpool(
                _references_in_saved_generation, config, payload["references"], lookup_task_id,
                album_id=album_id, album_key=str(context.get("album_key") or ""), track_paths=track_paths,
            )
        album_root = await run_in_threadpool(resolve_album_write_root_from_track_paths, config, track_paths)

        def commit_and_publish(commit):
            # This thread holds the album's database and folder locks: every wait from here is bounded.
            _run_on_loop_within(loop, authorize_current_selection, _COVER_SAVE_AUTHORIZATION_WAIT_SECONDS)

            def publish():
                committed = commit()
                if committed["changed"] or (
                    committed["replayed"] and committed["replay_publication_required"]
                ):
                    publish_ordered_cover_selection_for_tracks(
                        library_state, track_paths, committed["selected_covers"],
                        cover_revision=committed.get("cover_revision"),
                    )
                return committed

            # The shared owner holds the runtime lock through commit and
            # publication. A replay may repair a lost publication without
            # cancelling a scan started after the original mutation.
            committed = state_service.run_authoritative_cover_commit_for_state(
                library_state, publish,
                should_supersede_scan=lambda value: value["changed"],
            )
            # A previous response may have failed after primary publication
            # but before all projections were invalidated. Replays repeat this
            # idempotent refresh even when the primary cache already matches.
            if committed["changed"] or committed["replayed"]:
                state_service.invalidate_targeted_library_projections(
                    library_state, config, revision=committed["inventory_mutation_revision"],
                    affected_album_keys=(context["album_key"],),
                    lock_timeout_seconds=state_service.COVER_COMMIT_RUNTIME_LOCK_WAIT_SECONDS,
                )

        downloads = await run_in_threadpool(
            _download_online_cover_choices, config, album_id=album_id, album_root=album_root, payload=payload,
        )
        try:
            result = await run_in_threadpool(
                persist_ordered_cover_selection_for_config, config,
                track_paths=track_paths, album_root=album_root, expected_album_id=album_id,
                **payload, commit_guard=commit_and_publish, downloads=downloads.paths,
                settle_written=downloads.settle_written,
            )
        except (CoverMutationCommitUncertainError, CoverMutationFinalizationError):
            raise  # The selection may name these downloads: keep them.
        except Exception:
            # Definitely not saved: the album folder returns to how it was, so a cover that
            # never committed cannot stand in for the saved one.
            await run_in_threadpool(downloads.undo)
            raise
        # The cover-existing copy a download made of the replaced cover.jpg, named before finish() forgets it.
        replaced_cover_backup = None if result["replayed"] else next((
            promotion.reserve_artifact for promotion in downloads.promotions
            if getattr(promotion, "reserve_artifact", None) is not None
        ), None)
        # A replay saved nothing new, so this request's downloads are not referenced.
        await run_in_threadpool(downloads.undo if result["replayed"] else downloads.finish)
        await _update_cover_listing_after_write(request, album_root, track_paths)
    except OnlineCoverDownloadFailed:
        return JSONResponse({"ok": False, "error": "This online cover could not be downloaded. Your current cover is unchanged."}, status_code=502)
    except artbox_same_picture.SamePictureRefused as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    except HTTPException:
        raise
    except (OrderedCoverSelectionConflict, user_cover_choice.ChosenImageChanged):
        return JSONResponse({"ok": False, "error": "The album or cover selection changed. Reload before saving again."}, status_code=409)
    except InvalidOrderedCoverSelection:
        return JSONResponse({"ok": False, "error": "Select up to three distinct cover references."}, status_code=422)
    except (ValueError, FileNotFoundError):
        return JSONResponse({"ok": False, "error": "An album or cover source is unavailable."}, status_code=404)
    except CoverMutationCommitUncertainError:
        return JSONResponse({"ok": False, "persisted": None, "error": "Save confirmation was interrupted. Retry the same request to check its outcome."}, status_code=503)
    except CoverMutationFinalizationError:
        return JSONResponse({"ok": False, "persisted": True, "error": "The selection was saved, but its display could not refresh. Retry the same request."}, status_code=503)
    except Exception:
        return JSONResponse({"ok": False, "error": "Cover selection is temporarily unavailable. Retry the same request."}, status_code=503)
    if downloads.provenance and not result["replayed"]:
        # Album Details shows a downloaded cover's provider badge (album page setting, owner 2026-11-17).
        # The cover is saved either way; a failure here only loses the badge.
        try:
            await run_in_threadpool(
                record_local_cover_provenance, config,
                library_id=request.state.current_actor.current_library_id, provenance=downloads.provenance,
            )
        except Exception as error:
            await log_caught_off_event_loop(
                logging.getLogger(__name__).exception, "Could not record the provider of a downloaded cover.",
                error=error)
    # Which lookup and provider each saved cover came from, including downloaded online covers.
    provenance = {
        item["selection_id"]: (
            _ordered_remote_cover_provenance(item) if item["kind"] == "remote"
            else downloads.provenance.get(str(item.get("path") or ""))
        )
        for item in result["selected_covers"]
    }
    lookup_task = await _answer_cover_lookup_with_ordered_save(
        config, lookup_task_id, track_paths=track_paths, album_id=album_id,
        album_key=str(context.get("album_key") or ""), provenance=list(provenance.values()),
    )
    # Source URLs remain private. An editor with remote-read authority also sees which lookup and
    # provider each online cover came from; retaining an opaque saved ID discloses neither.
    from music_app.services.policy_asgi import allowed_actions_for_request

    remote_details = allowed_actions_for_request(
        request, ("library.covers.remote.read",),
    ).as_payload().get("library.covers.remote.read") is True
    # The fields the single-cover saves answered with: the saved primary file (which the cover reference
    # boundary publishes as `selected_cover_ref`, never as a path), its revision, the cover-existing copy a
    # replaced cover.jpg became, and the album as now saved. A save that published nothing reads nothing
    # from the shared library state, so it leaves that state exactly as it was.
    primary = next(iter(result["selected_covers"]), None)
    published = result["changed"] or (result["replayed"] and result.get("replay_publication_required"))
    updated_albums = (
        await run_in_threadpool(find_albums_by_track_paths_in_state, library_state, track_paths)
        if published else []
    )
    return JSONResponse({
        "ok": True, "album_ref": str(album_id),
        "selected_cover_path": (
            str(primary["path"]) if primary and primary.get("kind") == "local" and primary.get("path") else None
        ),
        "cover_revision": result.get("cover_revision"),
        "replaced_cover_backup": _replaced_cover_backup_payload(replaced_cover_backup),
        "updated_albums": updated_albums,
        "updated_album": updated_albums[0] if updated_albums else None,
        "selected_covers": [
            {"selection_id": item["selection_id"], "kind": item["kind"],
             **((provenance[item["selection_id"]] or {}) if remote_details else {})}
            for item in result["selected_covers"]
        ],
        "selected_covers_revision": result["selected_covers_revision"],
        "changed": result["changed"], "replayed": result["replayed"],
        "lookup_task": lookup_task,
    })


def _ordered_remote_cover_provenance(item: Mapping[str, object]) -> dict[str, str]:
    """The lookup and provider an online cover was chosen from; never its URL."""
    return {
        "candidate_id": str(item.get("candidate_id") or ""),
        "lookup_task_id": _uuid_hex(str(item.get("candidate_generation") or "")),
        "source": str(item.get("source") or ""),
        "source_label": str(item.get("source_label") or ""),
    }


async def _answer_cover_lookup_with_ordered_save(
    config, lookup_task_id: str, *, track_paths: set[str], album_id: int, album_key: str,
    provenance: list[Mapping[str, str] | None],
) -> dict[str, object] | None:
    """Mark the lookup notification a saved choice answers, naming the candidate taken from it."""
    if not lookup_task_id:
        return None
    task = cover_lookup_result(lookup_task_id) or await run_in_threadpool(
        load_cover_lookup_notification, dict(config), lookup_task_id,
    ) or {}
    if not task or not _task_matches_album_context(
        task, track_paths=track_paths, album_id=album_id, album_key=album_key,
    ):
        return None
    chosen = next((
        item["candidate_id"] for item in provenance
        if item and item["lookup_task_id"] == _uuid_hex(lookup_task_id)
    ), "")
    return await run_in_threadpool(
        lambda: mark_cover_lookup_task_notification_action_taken(
            lookup_task_id, config=config, selected_candidate_id=chosen,
        ),
    )


def _references_in_saved_generation(
    config, references: list[dict[str, object]], lookup_task_id: str,
    *, album_id: int, album_key: str, track_paths: set[str],
) -> list[dict[str, object]]:
    """Name a lookup's cover by the album's saved search when that search lists the same cover.

    A stopped or resumed lookup shows candidates saved under another search's id. Only this album's own lookup
    qualifies, and only for a candidate with the same id and URL; anything else stays a changed-candidates conflict.
    """
    named_by_lookup = [
        item for item in references
        if item.get("kind") == "remote"
        and _same_cover_lookup_generation(item.get("candidate_generation"), lookup_task_id)
    ]
    if not named_by_lookup:
        return references
    snapshot = AlbumCoverCandidateSnapshotRepository(config).get_for_album_context(album_id=album_id) or {}
    generation = str(snapshot.get("search_generation") or "")
    if not generation or _same_cover_lookup_generation(generation, lookup_task_id):
        return references
    task = cover_lookup_result(lookup_task_id) or load_cover_lookup_notification(dict(config), lookup_task_id) or {}
    if not task or not _task_matches_album_context(
        task, track_paths=track_paths, album_id=album_id, album_key=album_key,
    ):
        return references

    def covers(candidates):
        return {(item.get("id"), item.get("url")) for item in candidates or [] if isinstance(item, Mapping)}

    same_ids = {cover[0] for cover in covers(task.get("possible_matches")) & covers(snapshot.get("candidates"))}
    return [
        {**item, "candidate_generation": generation}
        if item in named_by_lookup and item["candidate_id"] in same_ids else item
        for item in references
    ]


_COVER_SAVE_AUTHORIZATION_WAIT_SECONDS = 10.0


def _run_on_loop_within(loop, coroutine_function, timeout_seconds: float):
    """Run a coroutine on the request's loop from a worker thread, waiting at most `timeout_seconds`."""
    future = asyncio.run_coroutine_threadsafe(coroutine_function(), loop)
    try:
        return future.result(timeout=timeout_seconds)
    except FutureTimeoutError:
        future.cancel()
        raise TimeoutError("The cover save could not be confirmed in time.") from None


class OnlineCoverDownloadFailed(RuntimeError):
    """An online cover chosen for download could not be fetched or written."""


@dataclass
class _OnlineCoverDownloads:
    """Album files written for online choices before their Save commits, and how to undo them."""

    paths: dict[tuple[str, str], str] = field(default_factory=dict)
    provenance: dict[str, dict[str, str]] = field(default_factory=dict)
    promotions: list = field(default_factory=list)
    files: list[Path] = field(default_factory=list)
    # The promoted cover.jpg's bytes, as the Save expects them when it commits.
    expected: list[user_cover_choice.ChosenImage] = field(default_factory=list)

    @property
    def settle_written(self):
        return ([image.path for image in self.expected], self._settle) if self.expected else None

    def _settle(self, connection) -> None:
        """Under the Save's locks: an automatic write that replaced cover.jpg since the download is undone, and it
        is what the folder returns to when the Save fails."""
        for promotion, image in zip(self.promotions, self.expected):
            replaced = user_cover_choice.replaced_by_automatic_write(connection, image)
            if replaced is not None:
                promotion.prior_cover_existed, promotion.prior_cover_bytes = True, replaced
                promotion.prior_cover_atime_ns = promotion.prior_cover_mtime_ns = None
                _atomic_replace_file_bytes(image.path, image.raw_bytes)

    def undo(self) -> None:
        for promotion in self.promotions:
            rollback_local_image_promotion(promotion)
        for path in self.files:
            path.unlink(missing_ok=True)
        self.promotions, self.files = [], []

    def finish(self) -> None:
        for promotion in self.promotions:
            complete_local_image_promotion(promotion)
        self.promotions, self.files = [], []


def _download_online_cover_choices(config, *, album_id: int, album_root: Path | None,
                                   payload: Mapping[str, object]) -> _OnlineCoverDownloads:
    """Download every chosen online cover except linked ones (Spotify) into the album folder.

    The first cover becomes cover.jpg (the previous one is kept as a cover-existing copy) unless
    the same Save also selects the current cover.jpg; others become cover-2.jpg, cover-3.jpg,
    never overwriting a file. Local files are only selected, never copied or renamed.
    """
    downloads = _OnlineCoverDownloads()
    references = list(payload["references"])
    if not any(item.get("kind") == "remote" for item in references):
        return downloads
    prior = load_cover_selections_for_config(config, {album_id}).get(album_id) or {}
    if (prior.get("selected_covers_last_request") or {}).get("mutation_id") == str(UUID(payload["mutation_id"])):
        return downloads  # A retry of a saved request replays it without downloading again.
    snapshot = AlbumCoverCandidateSnapshotRepository(config).get_for_album_context(album_id=album_id) or {}
    try:
        generation = str(UUID(str(snapshot.get("search_generation"))))
    except ValueError:
        return downloads  # The Save itself reports the changed candidates.
    candidates, invalid = sanitize_persisted_candidate_snapshot(snapshot.get("candidates"))
    by_id = {candidate.get("id"): candidate for candidate in ([] if invalid else candidates)}
    prior_paths = {item["selection_id"]: item.get("path") for item in prior.get("selected_covers", [])}
    named = [item.get("path") for item in references if item.get("kind") == "local"]
    named += [prior_paths.get(item["selection_id"]) for item in references if "selection_id" in item]
    if any(item.get("retain_current") is True for item in references):
        named.append(prior.get("selected_cover_path"))
    cover_jpg = str(album_root / "cover.jpg").casefold() if album_root is not None else ""
    keep_cover_jpg = any(path and str(path).casefold() == cover_jpg for path in named)
    try:
        for index, reference in enumerate(references):
            if reference.get("kind") != "remote" or str(UUID(reference["candidate_generation"])) != generation:
                continue
            candidate = by_id.get(reference["candidate_id"])
            if candidate is None or candidate.get("source") in DISPLAY_ONLY_REMOTE_SOURCES:
                continue
            if album_root is None:
                raise OnlineCoverDownloadFailed("The album folder is unavailable.")
            raw_bytes, _mime_type = fetch_remote_cover_bytes(str(candidate.get("url") or ""), config=config)
            prepared = prepare_remote_cover_bytes_for_authoritative_write(raw_bytes or b"")
            if not prepared:
                raise OnlineCoverDownloadFailed("The online cover is not a readable image.")
            if index == 0 and not keep_cover_jpg:
                promotion = begin_prepared_remote_cover_promotion(album_root, prepared)
                if promotion is None:
                    raise OnlineCoverDownloadFailed("The online cover is not a readable image.")
                downloads.promotions.append(promotion)
                downloads.expected.append(user_cover_choice.expected_cover_file(promotion.cover_path, prepared))
                path = promotion.cover_path
            else:
                path = write_new_cover_file(album_root, prepared, f"cover-{index + 1}.jpg")
                downloads.files.append(path)
            downloads.paths[(candidate["id"], generation)] = str(path)
            downloads.provenance[str(path)] = {
                "candidate_id": str(candidate["id"]), "lookup_task_id": UUID(generation).hex,
                "source": str(candidate.get("source") or ""),
                "source_label": str(candidate.get("source_label") or ""),
                # The provider's page for this album, which the badge links to (owner 2026-12-05).
                **({"album_url": str(candidate["album_url"])} if candidate.get("album_url") else {}),
            }
    except Exception as exc:
        downloads.undo()
        if isinstance(exc, OnlineCoverDownloadFailed):
            raise
        raise OnlineCoverDownloadFailed("The online cover could not be downloaded.") from exc
    return downloads


def _uuid_hex(value: str) -> str:
    # Lookup task IDs are the hex form of the candidate search generation.
    try:
        return UUID(value).hex
    except ValueError:
        return value


@router.post("/utilities/cover-lookup/local-delete")
async def utilities_cover_lookup_local_delete(request: Request) -> JSONResponse:
    config = _app_config(request)
    logger = _app_logger(request)
    library_state = _library_state(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    album, album_error = _require_album_payload(payload)
    if album_error is not None:
        return _json_response(album_error)
    source_path = str(payload.get("source_path") or "").strip()
    next_cover_path = str(payload.get("next_cover_path") or "").strip()
    album, album_context = await _resolve_album_payload_context(config, album or {})
    if album_context is None:
        return _json_response(({"ok": False, "error": "Album root could not be resolved"}, 400))
    try:
        resolved = await run_in_threadpool(
            validate_local_cover_source,
            config,
            album_context.album_root,
            source_path,
            track_paths=album_context.track_paths,
        )
    except ValueError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 400))
    except FileNotFoundError:
        return _json_response(({"ok": False, "error": "Selected image was not found"}, 404))
    preflight_error = await _legacy_cover_mutation_preflight(
        config, album_context.track_paths, deleting_source_path=resolved,
    )
    if preflight_error is not None:
        return preflight_error
    # Owner (2026-11-24): the lookup names the card it selects next (its first remaining LOCAL card); a name
    # that is no longer one of the album's images falls back to the best remaining one.
    try:
        chosen_next = await run_in_threadpool(
            validate_local_cover_source,
            config, album_context.album_root, next_cover_path, track_paths=album_context.track_paths,
        ) if next_cover_path else None
    except (ValueError, FileNotFoundError):
        chosen_next = None
    try:
        copy_outcome = await run_in_threadpool(
            _delete_selected_image_and_its_copy, config, logger, library_state, album_context, resolved, chosen_next,
        )
    except OrderedCoverSelectionConflict as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 409))
    if isinstance(copy_outcome, DeletedCoverCopy):
        copy_outcome = await _select_next_cover_after_deleted_copy(
            request, config, logger, library_state, album, album_context, copy_outcome,
        )
    if isinstance(copy_outcome, Response):
        return copy_outcome
    if copy_outcome is not None:
        updated_albums, updated_problematic_album = copy_outcome
        await _update_cover_listing_after_write(
            request, album_context.album_root, album_context.track_paths, removed=resolved,
        )
        return JSONResponse({
            "ok": True,
            "updated_albums": updated_albums,
            "updated_album": updated_albums[0] if updated_albums else None,
            "updated_problematic_album": updated_problematic_album,
            "gallery": await _serialize_cover_gallery_from_asgi(
                request, album_context.album_root, album_context.track_paths,
            ),
        })
    outcome = await run_in_threadpool(
        _delete_local_cover_and_repoint, config, logger, library_state, album, album_context,
        source_path, resolved, chosen_next,
    )
    if isinstance(outcome, Response):
        return outcome
    updated_albums, updated_problematic_album, finalization_error = outcome
    await _update_cover_listing_after_write(
        request, album_context.album_root, album_context.track_paths, removed=resolved,
    )
    if finalization_error is not None:
        return finalization_error
    if updated_albums:
        try:
            # The album as Postgres holds it after the write, read by its track paths (audit 2026-12-09).
            updated_problematic_album = await run_in_threadpool(
                PostgresLibraryBrowseRepository(config).build_problematic_album_payload_by_track_paths,
                set(album_context.track_paths),
            )
        except Exception:
            return _json_response(({"ok": False, "persisted": True,
                                    "error": "Cover selection was saved, but its details could not be refreshed. Reload the app."}, 500))
    return JSONResponse(
        {
            "ok": True,
            "updated_albums": updated_albums,
            "updated_album": updated_albums[0] if updated_albums else None,
            "updated_problematic_album": updated_problematic_album,
            "gallery": await _serialize_cover_gallery_from_asgi(
                request, album_context.album_root, album_context.track_paths,
            ),
        }
    )


def _delete_local_cover_and_repoint(config, logger, library_state, album, album_context, source_path, resolved, chosen_next):
    """Rank the remaining images and delete the source in one cover mutation, off the event loop.

    Returns the response for a failure that persisted nothing, else (updated albums, updated problematic
    album, the response for a commit whose finalization failed or None).
    """
    candidate_dimensions = {}
    candidate_revisions = {}

    def prepare_candidate(path):
        dimensions, revision = prepare_local_cover_image(path, image_dimensions)
        candidate_dimensions[path] = dimensions
        candidate_revisions[path] = revision
        return dimensions

    try:
        candidates = ranked_local_cover_candidates(
            album_context.album_root, image_extensions=set(config["IMAGE_EXTENSIONS"]),
            image_dimensions=prepare_candidate, is_squareish_cover=is_squareish_cover,
            score_image=score_image,
        )
    except OrderedCoverSelectionConflict as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 409))
    if chosen_next in candidates:
        candidates = [chosen_next, *(path for path in candidates if path != chosen_next)]
    updated_albums: list[dict[str, object]] = []
    updated_problematic_album = None

    def delete(scope):
        fresh_source = validate_local_cover_source(
            config, album_context.album_root, source_path,
            track_paths=album_context.track_paths,
        )
        if fresh_source != resolved:
            raise OrderedCoverSelectionConflict("The image source moved while deletion was prepared. Retry the deletion.")
        # A choice shown as absent whose file is back is still the album's choice: deleting it gives it up too.
        metadata = scope.get("metadata")
        chosen = scope.get("cover_path") or absent_cover_path(metadata if isinstance(metadata, dict) else {})
        active = Path(chosen) if chosen else None
        return delete_local_cover_effect(
            source_path=fresh_source, active_cover_path=active,
            prepared_candidates=candidates, prepared_dimensions=candidate_dimensions,
            prepared_revisions=candidate_revisions,
        )

    def commit_deleted(commit, effect):
        def publish():
            nonlocal updated_albums, updated_problematic_album
            commit()
            if effect.selection is not None:
                def apply(state):
                    return apply_cover_path_for_tracks(
                        album_context.track_paths, effect.value, config=config, logger=logger,
                        library_state=state,
                        cover_revision=effect.selection.get("cover_revision"),
                        selected_local_cover_source_path=effect.selection.get("selected_local_cover_source_path"),
                        local_cover_dimensions=candidate_dimensions.get(effect.value, (None, None)),
                        schedule_cache_update=False, include_problematic_album=False,
                    )

                updated_albums, updated_problematic_album = apply(library_state)
                if not updated_albums and str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip():
                    # The answer names the album even when the runtime library does not hold it, as on main.
                    updated_albums, updated_problematic_album = apply(
                        _load_selected_album_state(config, library_state, album_context.track_paths),
                    )
        return state_service.run_authoritative_cover_commit_for_state(library_state, publish)

    try:
        run_cover_mutation_for_config(
            config, track_paths=album_context.track_paths, album_root=album_context.album_root,
            source_paths=(Path(source_path), resolved, *candidates), affected_paths=(resolved,),
            expected_album_id=_album_id(album), allow_ordered_selection=True,
            mutate=delete, commit_guard=commit_deleted,
        )
    except OrderedCoverSelectionConflict as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 409))
    except ValueError:
        return _json_response(({"ok": False, "error": "Album cover selection could not be resolved."}, 409))
    except OSError as exc:
        # FTC-COVERS-037: which error refused the delete (on Windows, winerror 32 is a file still open elsewhere);
        # never the cover's path.
        LOGGER.warning("Local cover delete failed: %s", json.dumps({
            "error": type(exc).__name__, "errno": exc.errno, "winerror": getattr(exc, "winerror", None),
        }))
        return _json_response(({"ok": False, "error": "Album cover selection is unavailable. Try again."}, 503))
    except CoverMutationCommitUncertainError as exc:
        return _json_response(({"ok": False, "persisted": None, "error": str(exc)}, 503))
    except CoverMutationFinalizationError as exc:
        return updated_albums, updated_problematic_album, _json_response(
            ({"ok": False, "persisted": True, "error": str(exc)}, 500),
        )
    return updated_albums, updated_problematic_album, None


def _delete_selected_image_and_its_copy(
    config: dict[str, object],
    logger: logging.Logger,
    library_state: dict[str, object],
    album_context: CoverAlbumContext,
    resolved: Path,
    chosen_next: Path | None,
) -> Response | DeletedCoverCopy | tuple[list[dict[str, object]], dict[str, object] | None] | None:
    """Owner (2026-11-24): deleting the selected image also replaces the app's copy of it in cover.jpg.

    None when `resolved` is not the selected source of the album's cover.jpg copy; the adapter delete owns
    every other case. Only a single-cover selection has such a copy: the preflight already refused deleting
    any image an ordered selection holds, and the writers below refuse an ordered album again.
    """
    def delete():
        if not resolved.is_file():  # another request deleted it while this one waited for the folder
            return _json_response(({"ok": False, "error": "Selected image was not found"}, 404))
        # Postgres owns the selection; the runtime cache is read only where there is no database to ask.
        selection_state = (
            _load_selected_album_state(config, library_state, album_context.track_paths)
            if str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
            else library_state
        )
        file_cache = selection_state.get("file_cache", {}) or {}
        active_cover = active_cover_path_for_track_paths_in_state(file_cache, album_context.track_paths)
        selected_sources = {
            Path(str(entry.get("selected_local_cover_source_path"))).resolve(strict=False)
            for path in album_context.track_paths
            if isinstance(entry := file_cache.get(path), dict) and entry.get("selected_local_cover_source_path")
        }
        app_copy = (album_context.album_root / "cover.jpg").resolve(strict=False)
        if not (
            active_cover is not None and Path(active_cover).resolve(strict=False) == app_copy
            and app_copy != resolved.resolve(strict=False) and app_copy.is_file()
            and resolved.resolve(strict=False) in selected_sources
        ):
            return None
        deleted = delete_selected_cover_and_its_copy(
            album_root=album_context.album_root,
            source_path=resolved,
            copy_path=app_copy,
            chosen_next=chosen_next,
            image_extensions=set(config["IMAGE_EXTENSIONS"]),
            image_dimensions=image_dimensions,
            is_squareish_cover=is_squareish_cover,
            score_image=score_image,
        )
        if deleted.next_cover is not None:
            return deleted  # selected after this lock is released, by the local-select path
        # No image remains: the selection is cleared, as when the active cover itself is deleted.
        try:
            persist_cover_selection_for_tracks(
                album_context.track_paths, None, config=config, logger=logger,
                cover_selection_origin=None, clear_selection=True,
            )
        except Exception:
            restore_deleted_cover_copy(deleted)
            raise
        updated_albums, updated_problematic_album = apply_cover_path_for_tracks(
            album_context.track_paths, None, config=config, logger=logger,
            library_state=library_state, schedule_cache_update=False,
        )
        if selection_state is not library_state:
            # The answer names the album even when the runtime library does not hold it.
            updated_albums, updated_problematic_album = apply_cover_path_for_tracks(
                album_context.track_paths, None, config=config, logger=logger,
                library_state=selection_state, schedule_cache_update=False,
            )
        return updated_albums, updated_problematic_album

    return run_serialized_cover_selection(album_context.album_root, delete, resolved.parent)


async def _select_next_cover_after_deleted_copy(
    request: Request,
    config: dict[str, object],
    logger: logging.Logger,
    library_state: dict[str, object],
    album: JsonDict | None,
    album_context: CoverAlbumContext,
    deleted: DeletedCoverCopy,
) -> Response | tuple[list[dict[str, object]], dict[str, object] | None]:
    """The next card becomes the selection the way a click selects it, writing it into cover.jpg."""
    selected_inventory_state = await _selected_cover_inventory_state(config, library_state, album_context.track_paths)
    response = await run_in_threadpool(
        _utilities_cover_lookup_local_select_response, selected_inventory_state, album_context, album, config,
        str(deleted.next_cover), logger, library_state, await history_scope_for_request(request, required=False),
        perf_counter(),
    )
    if response.status_code != 200:
        await run_in_threadpool(restore_deleted_cover_copy, deleted)
        return response
    selection = json.loads(response.body)
    return selection["updated_albums"], selection["updated_problematic_album"]


def _replaced_cover_backup_payload(backup_path: Path | None) -> dict[str, str] | None:
    """Name the cover-existing-N.jpg that now holds the replaced cover.jpg, so clients rename its card.

    The path leaves only as a candidate reference (`candidate_cover_ref`), like every lookup card.
    """
    if backup_path is None:
        return None
    return {
        "candidate_cover_path": str(backup_path),
        "filename": backup_path.name,
        "relative_path": backup_path.name,
        "sort_relative_path": backup_path.name.casefold(),
    }


async def _selected_cover_inventory_state(
    config: dict[str, object],
    library_state: dict[str, object],
    track_paths: set[str],
) -> dict[str, object]:
    """Answer for one album without publishing it into the shared library state.

    An album the in-memory library does not hold is loaded request-locally from
    Postgres; the shared state keeps whatever its owners published.
    """
    file_cache = library_state.get("file_cache") or {}
    if not str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip() or all(
        path in file_cache for path in track_paths
    ):
        return library_state
    return await run_in_threadpool(_load_selected_album_state, config, library_state, track_paths)


def _load_selected_album_state(
    config: dict[str, object],
    library_state: dict[str, object],
    track_paths: set[str],
) -> dict[str, object]:
    """One album as Postgres has it now, request-local."""
    from music_app.services.library import build_albums_from_file_cache
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(config)
    paths = {
        str(track.get("path") or "").strip()
        for album in repository.build_album_payloads_by_track_paths(track_paths)
        for track in album.get("tracks", [])
        if str(track.get("path") or "").strip()
    }
    entries = repository.build_track_file_entries_by_paths(paths)
    return {**library_state, "file_cache": entries, "albums": build_albums_from_file_cache(entries)}


@router.post("/utilities/cover-lookup/local-select")
async def utilities_cover_lookup_local_select(request: Request) -> JSONResponse:
    request_started_at = perf_counter()
    if client_surface_from_request(request) == "tv":
        return _json_response(({"ok": False, "error": "Local cover selection is unavailable on TV."}, 403))
    history_scope = await history_scope_for_request(request, required=False)
    config = _app_config(request)
    logger = _app_logger(request)
    library_state = _library_state(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    album, album_error = _require_album_payload(payload)
    if album_error is not None:
        return _json_response(album_error)
    source_path = str(payload.get("source_path") or "").strip()
    album, album_context = await _resolve_album_payload_context(config, album or {})
    if album_context is None:
        return _json_response(({"ok": False, "error": "Album root could not be resolved"}, 400))
    # An album saved through the ordered selection changes its artwork only through that selection.
    preflight_error = await _legacy_cover_save_preflight(config, album_context.track_paths)
    if preflight_error is not None:
        return preflight_error
    selected_inventory_state = await _selected_cover_inventory_state(
        config, library_state, album_context.track_paths,
    )
    return await run_in_threadpool(_utilities_cover_lookup_local_select_response, selected_inventory_state, album_context, album, config, source_path, logger, library_state, history_scope, request_started_at)


def _utilities_cover_lookup_local_select_response(
    selected_inventory_state: dict[str, object],
    album_context: CoverAlbumContext,
    album: JsonDict | None,
    config: dict[str, object],
    source_path: str,
    logger: logging.Logger,
    library_state: dict[str, object],
    history_scope: HistoryScope | None,
    request_started_at: float,
) -> JSONResponse:
    try:
        authoritative_track_paths = resolve_authoritative_album_track_paths(
            selected_inventory_state,
            album_context.track_paths,
            album_key=str(
                album.get("_persisted_album_key")
                or album.get("key")
                or album.get("album_ref")
                or ""
            ),
        )
    except ValueError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 409))
    try:
        resolved = validate_local_cover_source(
            config,
            album_context.album_root,
            source_path,
            track_paths=album_context.track_paths,
        )
    except ValueError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 400))
    except FileNotFoundError:
        return _json_response(({"ok": False, "error": "Selected image was not found"}, 404))

    def persistence_failed(exc: Exception, target_filename: str) -> JSONResponse:
        _log_local_cover_persistence_event(
            config,
            logger,
            "Local cover selection persistence failed",
            level="error",
            artist=str((album or {}).get("album_artist") or "").strip(),
            album=str((album or {}).get("name") or "").strip(),
            year=(album or {}).get("year"),
            target_filename=target_filename,
            error_kind=type(exc).__name__,
            history_scope=history_scope,
        )
        return _json_response(({"ok": False, "error": "Selected cover art could not be persisted."}, 500))

    try:
        chosen = _read_chosen_image(config, resolved)  # before any lock: what the user clicked
    except FileNotFoundError:
        return _chosen_image_changed_response()
    except Exception as exc:
        return persistence_failed(exc, resolved.name)
    try:
        resolution_finished_at = perf_counter()
        # The chosen file itself becomes the cover; the album folder is not written (owner 2026-12-06).
        promotion = begin_local_image_promotion(
            resolved,
            album_context.album_root,
            serialize_selection=True,
            chosen_bytes=chosen.raw_bytes,
            select_in_place=True,
        )
    except FileNotFoundError:
        return _chosen_image_changed_response()
    authoritative_cover = promotion.cover_path
    promotion_finished_at = perf_counter()
    updated_albums: list[dict[str, object]] = []
    updated_problematic_album = None
    runtime_refresh_error: Exception | None = None
    runtime_fallback_error: Exception | None = None
    commit_guard_called = False
    database_commit_completed = False
    lock_wait_ms = 0.0
    database_ms = 0.0
    runtime_refresh_ms = 0.0
    write_back = None

    def settle_selection(connection) -> tuple[int, ...]:
        nonlocal write_back
        write_back = user_cover_choice.settle_chosen_image(connection, chosen)
        return write_back.album_ids if write_back is not None else ()

    def refresh_runtime_state() -> None:
        nonlocal updated_albums, updated_problematic_album
        nonlocal runtime_refresh_error, runtime_fallback_error
        nonlocal runtime_refresh_ms
        runtime_started_at = perf_counter()
        try:
            updated_albums, updated_problematic_album = apply_cover_path_for_tracks(
                authoritative_track_paths,
                authoritative_cover,
                config=config,
                logger=logger,
                library_state=library_state,
                cover_revision=cover_revision,
                selected_local_cover_source_path=resolved,
                schedule_cache_update=False,
                include_problematic_album=False,
            )
        except Exception as exc:
            runtime_refresh_error = exc
            try:
                apply_authoritative_local_cover_fallback(
                    library_state=library_state,
                    track_paths=authoritative_track_paths,
                    cover_path=authoritative_cover,
                    cover_revision=cover_revision,
                    selected_local_cover_source_path=resolved,
                )
            except Exception as fallback_exc:
                runtime_fallback_error = fallback_exc
        finally:
            runtime_refresh_ms += (perf_counter() - runtime_started_at) * 1000

    def commit_cover_selection(commit_action) -> object:
        nonlocal commit_guard_called, lock_wait_ms, database_ms
        commit_guard_called = True
        lock_requested_at = perf_counter()

        def commit_and_refresh_runtime_state() -> object:
            nonlocal database_commit_completed
            nonlocal lock_wait_ms, database_ms
            lock_wait_ms += (perf_counter() - lock_requested_at) * 1000
            database_started_at = perf_counter()
            commit_result = user_cover_choice.commit_with_write_back(
                write_back, commit_action, replace_bytes=_atomic_replace_file_bytes,
            )
            database_ms += (perf_counter() - database_started_at) * 1000
            database_commit_completed = True
            if write_back is not None:
                # First: the replaced write can be this album's own, and the user's selection then has the last word.
                user_cover_choice.apply_write_back(library_state, write_back)
            refresh_runtime_state()
            return commit_result

        return state_service.run_authoritative_cover_commit_for_state(
            library_state,
            commit_and_refresh_runtime_state,
        )

    try:
        hash_started_at = perf_counter()
        cover_revision = cover_revision_for_path(authoritative_cover)
        chosen = user_cover_choice.measure_if_replaced(chosen, _chosen_image_dimensions)
        chosen_dimensions = None
        if resolved == authoritative_cover.resolve(strict=False):
            # Nothing was promoted, so the file may hold an automatic write this save is about to replace.
            cover_revision = chosen.revision
            if chosen.width and chosen.height:
                chosen_dimensions = (chosen.width, chosen.height)
        hash_ms = (perf_counter() - hash_started_at) * 1000
        persistence_started_at = perf_counter()
        persistence_result = persist_cover_selection_for_tracks(
            authoritative_track_paths,
            authoritative_cover,
            config=config,
            logger=logger,
            cover_revision=cover_revision,
            selected_local_cover_source_path=resolved,
            cover_selection_origin="user",
            explicit_selection=True,
            commit_guard=commit_cover_selection,
            prepare_selection=settle_selection,
            local_cover_dimensions=chosen_dimensions,
            accepted_order=chosen.accepted_order,
            cover_file_written=resolved != authoritative_cover.resolve(strict=False),  # promoted
        )
        persistence_ms = (perf_counter() - persistence_started_at) * 1000
        if write_back is not None:
            _invalidate_local_cover_inventory(config, write_back.track_paths)
    except Exception as exc:
        if database_commit_completed:
            complete_local_image_promotion(promotion)
            _log_local_cover_persistence_event(
                config,
                logger,
                "Local cover post-commit finalization failed",
                level="error",
                artist=str((album or {}).get("album_artist") or "").strip(),
                album=str((album or {}).get("name") or "").strip(),
                year=(album or {}).get("year"),
                target_filename=authoritative_cover.name,
                error_kind=type(exc).__name__,
             history_scope=history_scope)
            return _json_response(
                (
                    {
                        "ok": False,
                        "persisted": True,
                        "selected_cover_path": str(authoritative_cover),
                        "cover_revision": cover_revision,
                        "error": "Selected cover art was persisted, but runtime state could not be finalized. Reload the app.",
                    },
                    500,
                )
            )
        try:
            rollback_local_image_promotion(promotion)
        except Exception as rollback_exc:
            _log_local_cover_persistence_event(
                config,
                logger,
                "Local cover promotion rollback failed",
                level="error",
                artist=str((album or {}).get("album_artist") or "").strip(),
                album=str((album or {}).get("name") or "").strip(),
                year=(album or {}).get("year"),
                target_filename=authoritative_cover.name,
                error_kind=type(rollback_exc).__name__,
             history_scope=history_scope)
        if isinstance(exc, user_cover_choice.ChosenImageChanged):
            return _chosen_image_changed_response(exc)
        return persistence_failed(exc, authoritative_cover.name)
    try:
        if not commit_guard_called:
            state_service.run_authoritative_cover_commit_for_state(
                library_state,
                refresh_runtime_state,
            )
    finally:
        # The per-album promotion lock covers filesystem promotion through the
        # committed runtime-state patch, but not logging or response shaping.
        complete_local_image_promotion(promotion)
    if selected_inventory_state is not library_state and runtime_refresh_error is None:
        updated_albums = [
            _authoritative_local_cover_album_payload(selected_album, authoritative_cover, cover_revision)
            for selected_album in find_albums_by_track_paths_in_state(
                selected_inventory_state, authoritative_track_paths
            )
        ]
    if runtime_refresh_error is not None:
        updated_albums = [
            _authoritative_local_cover_album_payload(
                album or {},
                authoritative_cover,
                cover_revision,
            )
        ]
        updated_problematic_album = None
        _log_local_cover_persistence_event(
            config,
            logger,
            "Local cover runtime refresh failed",
            level="error",
            artist=str((album or {}).get("album_artist") or "").strip(),
            album=str((album or {}).get("name") or "").strip(),
            year=(album or {}).get("year"),
            target_filename=authoritative_cover.name,
            error_kind=type(runtime_refresh_error).__name__,
         history_scope=history_scope)
    interrupted_scan_mode = (
        state_service.take_cover_selection_interrupted_scan_mode_for_state(
            library_state
        )
    )
    if interrupted_scan_mode is not None:
        state_service.start_background_refresh_for_state(
            library_state,
            config,
            logger,
            force=True,
            scan_mode=interrupted_scan_mode,
        )
    if runtime_fallback_error is not None:
        _log_local_cover_persistence_event(
            config,
            logger,
            "Local cover authoritative runtime fallback failed",
            level="error",
            artist=str((album or {}).get("album_artist") or "").strip(),
            album=str((album or {}).get("name") or "").strip(),
            year=(album or {}).get("year"),
            target_filename=authoritative_cover.name,
            error_kind=type(runtime_fallback_error).__name__,
         history_scope=history_scope)
        return _json_response(
            (
                {
                    "ok": False,
                    "persisted": True,
                    "selected_cover_path": str(authoritative_cover),
                    "cover_revision": cover_revision,
                    "error": "Selected cover art was persisted, but runtime state could not be refreshed. Reload the app.",
                },
                500,
            )
        )
    _log_local_cover_persistence_event(
        config,
        logger,
        "Local cover selection persisted",
        level="info",
        artist=str((album or {}).get("album_artist") or "").strip(),
        album=str((album or {}).get("name") or "").strip(),
        year=(album or {}).get("year"),
        target_filename=authoritative_cover.name,
        album_rows_updated=int(persistence_result.get("album_rows_updated") or 0),
        track_file_rows_updated=int(persistence_result.get("track_file_rows_updated") or 0),
        timings_ms={
            "resolve_and_validate": round((resolution_finished_at - request_started_at) * 1000, 2),
            "promotion": round((promotion_finished_at - resolution_finished_at) * 1000, 2),
            "hash": round(hash_ms, 2),
            "persistence": round(persistence_ms, 2),
            "lock_wait": round(lock_wait_ms, 2),
            "database": round(database_ms, 2),
            "runtime_refresh": round(runtime_refresh_ms, 2),
            "total": round((perf_counter() - request_started_at) * 1000, 2),
        },
     history_scope=history_scope)
    return JSONResponse(
        {
            "ok": True,
            "selected_cover_path": str(authoritative_cover),
            "cover_revision": cover_revision,
            "replaced_cover_backup": _replaced_cover_backup_payload(promotion.reserve_artifact),
            "updated_albums": updated_albums,
            "updated_album": updated_albums[0] if updated_albums else None,
            "updated_problematic_album": updated_problematic_album,
        }
    )


async def _additional_artwork_album_context(request: Request, payload: Mapping[str, object]):
    """Resolve the persisted album for an additional-artbox mutation, or an error response."""
    if client_surface_from_request(request) == "tv":
        return None, None, None, ({"ok": False, "error": "Artbox changes are unavailable on TV."}, 403)
    config = _app_config(request)
    album, album_error = _require_album_payload(payload)
    if album_error is not None:
        return None, None, None, album_error
    album, album_context = await _resolve_album_payload_context(config, album or {})
    if album_context is None:
        return None, None, None, ({"ok": False, "error": "Album root could not be resolved"}, 400)
    _repository, album_id, identity_error = await run_in_threadpool(
        _resolved_snapshot_album_context, config, album, album_context.track_paths,
    )
    if identity_error is not None or album_id is None:
        return None, None, None, identity_error or ({"ok": False, "error": "Album identity could not be resolved"}, 409)
    return album, album_context, album_id, None


def _read_chosen_image(config: dict[str, object], path: Path) -> user_cover_choice.ChosenImage:
    from music_app.services.postgres_connections import leased_connection

    return user_cover_choice.read_chosen_image(
        lambda: leased_connection(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")), path,
    )


def _chosen_image_dimensions(raw_bytes: bytes) -> tuple[int | None, int | None]:
    decoded = decode_image_bytes(raw_bytes)
    if decoded is None:
        return None, None
    image, width, height = decoded
    image.close()
    return width, height


def _chosen_image_changed_response(exc: user_cover_choice.ChosenImageChanged | None = None) -> JSONResponse:
    return _json_response(({"ok": False, "error": str(exc or user_cover_choice.IMAGE_CHANGED_MESSAGE)}, 409))


def _accept_cover_save(config: Mapping[str, object]) -> int:
    """A user's cover save is accepted when its request arrives, before any download or lock (0322)."""
    from music_app.services.postgres_connections import leased_connection

    lap = persistence_lap()
    with leased_connection(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")) as connection:
        lap("connection_wait")
        accepted_order = user_cover_choice.accept_cover_save(connection)
        lap("statements")
    lap("commit")
    return accepted_order


@contextmanager
def _cover_save_step(phase_ms: dict[str, float], name: str) -> Iterator[None]:
    """One write of an accepted cover save: its database steps, and the rest (a worker thread's wait, Python)."""
    started_at = perf_counter()
    with collect_persistence_stages() as stages:
        yield
    elapsed_ms = (perf_counter() - started_at) * 1000
    phase_ms.update({f"{name}.{stage}": round(stage_ms, 2) for stage, stage_ms in stages.items()})
    phase_ms[f"{name}.rest"] = round(elapsed_ms - sum(stages.values()), 2)


def _invalidate_local_cover_inventory(config: dict[str, object], track_paths) -> None:
    inventory = config.get("_LOCAL_COVER_INVENTORY")
    if inventory is None:
        return
    try:
        inventory.invalidate_paths(set(track_paths))
    except Exception:
        LOGGER.exception("Could not refresh local artwork inventory after the committed write-back.")


def _read_chosen_images(config: dict[str, object], paths: list[Path]) -> list[user_cover_choice.ChosenImage]:
    """Each clicked image of an artbox save, read before any lock, on one leased connection."""
    from music_app.services.postgres_connections import leased_connection

    return user_cover_choice.read_chosen_images(
        lambda: leased_connection(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")), paths,
    )


def _second_artbox_guard(album_root, album_id: int, chosen_paths: list[str]):
    """The same-picture rule (owner 2026-12-08), on the artbox save's own connection: one statement."""
    def guard(connection) -> None:
        artbox_same_picture.refuse_repeated_picture(
            connection, album_id=album_id, album_root=album_root, chosen=list(chosen_paths), into_first=False,
        )
    return guard


def _save_local_second_artbox(config, get_library_state, repository, chosen_images, selection, guard) -> list[dict[str, object]]:
    """The artbox save under the clicked images' folder locks, then the publication lock."""
    from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql
    from music_app.services.scan_cache_persistence import (
        _increment_cover_mutation_revision_sql,
        record_album_cover_changes,
    )

    write_backs: list[user_cover_choice.WriteBack] = []

    def prepare(connection) -> None:
        connection.execute(inventory_publication_advisory_lock_sql(caller="cover_write"))
        guard(connection)
        write_backs.extend(
            write_back for image in chosen_images
            if (write_back := user_cover_choice.settle_chosen_image(connection, image)) is not None
        )
        if write_backs:
            connection.execute(_increment_cover_mutation_revision_sql())  # a prepared scan holds the replaced revision
            # The second artbox's own album is not among the albums whose files are put back.
            record_album_cover_changes(
                connection, {album_id for write_back in write_backs for album_id in write_back.album_ids},
                names_every_change=False,
            )

    def commit(commit_action) -> object:
        # Each written-back file is replaced before the commit and put back if anything after it fails.
        for write_back in write_backs:
            commit_action = partial(
                user_cover_choice.commit_with_write_back, write_back, commit_action,
                replace_bytes=_atomic_replace_file_bytes,
            )
        return commit_action()

    def save() -> list[dict[str, object]]:
        nonlocal chosen_images
        chosen_images = [user_cover_choice.measure_if_replaced(image, _chosen_image_dimensions) for image in chosen_images]
        artworks = repository.save(**selection, prepare=prepare, commit_guard=commit)
        if write_backs:
            library_state = get_library_state()

            def apply() -> None:
                for write_back in write_backs:
                    user_cover_choice.apply_write_back(library_state, write_back)

            state_service.run_authoritative_cover_commit_for_state(library_state, apply)
            _invalidate_local_cover_inventory(config, [path for write_back in write_backs for path in write_back.track_paths])
        return artworks

    folders = [image.path.parent for image in chosen_images]
    return run_serialized_cover_selection(folders[0], save, *folders[1:])


@router.post("/utilities/cover-lookup/additional-artwork")
async def utilities_cover_lookup_additional_artwork(request: Request) -> JSONResponse:
    """Choose the ordered art, up to three covers, for an album's second artbox (slot 1). Slot 0 stays the album cover.

    No covers empties the artbox, as no cover does for the album cover (owner 2026-12-11)."""
    from music_app.services.album_additional_artworks_postgres import (
        ADDITIONAL_ARTWORK_SLOTS,
        MAX_ARTBOX_COVERS,
        AlbumAdditionalArtworkRepository,
    )
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    config = _app_config(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    try:
        slot = int(payload.get("slot"))
    except (TypeError, ValueError):
        slot = 0
    if slot not in ADDITIONAL_ARTWORK_SLOTS:
        return _json_response(({"ok": False, "error": "Only one additional artbox is allowed"}, 400))
    requested = payload.get("covers")
    if (not isinstance(requested, list) or len(requested) > MAX_ARTBOX_COVERS
            or not all(isinstance(item, Mapping) for item in requested)):
        return _json_response(({"ok": False, "error": "Select up to three covers, or none."}, 400))
    album, album_context, album_id, error = await _additional_artwork_album_context(request, payload)
    if error is not None:
        return _json_response(error)
    current = await run_in_threadpool(PostgresLibraryBrowseRepository(config).album_cover_by_id, album_id)
    first_artbox_urls = {
        str(current.get("remote_cover_url") or "").strip(),
        str(current.get("remote_cover_thumbnail_url") or "").strip(),
    }
    kinds = [str(item.get("source_kind") or "").strip() for item in requested]
    if any(kind not in {"local", "remote"} for kind in kinds):
        return _json_response(({"ok": False, "error": "Unsupported artwork source"}, 400))
    covers: list[dict[str, object]] = []
    local_paths: list[Path] = []
    resolved_local: list[Path] = []
    if "local" in kinds:
        try:
            # Validation reads the root settings once and checks each file on disk: off the event loop (BI-08).
            resolved_local = await run_in_threadpool(
                validate_local_cover_sources,
                config, album_context.album_root,
                [str(item.get("source_path") or "").strip() for item, kind in zip(requested, kinds) if kind == "local"],
                track_paths=album_context.track_paths,
            )
        except ValueError as exc:
            return _json_response(({"ok": False, "error": str(exc)}, 400))
        except FileNotFoundError:
            return _json_response(({"ok": False, "error": "Selected image was not found"}, 404))
    known_urls: set[str] = set()
    if "remote" in kinds:
        snapshot = await run_in_threadpool(
            AlbumCoverCandidateSnapshotRepository(config).get_for_album_context, album_id=album_id,
        ) or {}
        known_urls = {
            str(candidate.get(field) or "").strip()
            for candidate in list(snapshot.get("candidates") or [])
            if isinstance(candidate, Mapping)
            for field in ("url", "thumbnail_url")
        }

    async def save_failed(error: Exception) -> JSONResponse:
        await log_caught_off_event_loop(_app_logger(request).exception, "Second artbox save failed", error=error)
        return _json_response(({"ok": False, "error": "Selected art could not be saved."}, 500))

    resolved_sources = iter(resolved_local)
    for item, source_kind in zip(requested, kinds):
        if source_kind == "local":
            resolved = next(resolved_sources)
            if str(current.get("cover_path") or "").strip() == str(resolved):
                return _json_response(({"ok": False, "error": artbox_same_picture.FIRST_ARTBOX_REFUSAL}, 409))
            local_paths.append(resolved)
            covers.append({"source_kind": "local", "cover_path": str(resolved), "remote_url": None})
        else:
            remote_url = str(item.get("remote_url") or "").strip()
            if not remote_url.startswith(("https://", "http://")) or remote_url not in known_urls:
                return _json_response(({"ok": False, "error": "Choose one of this album's cover candidates"}, 400))
            if remote_url in first_artbox_urls:
                return _json_response(({"ok": False, "error": artbox_same_picture.FIRST_ARTBOX_REFUSAL}, 409))
            covers.append({"source_kind": "remote", "cover_path": None, "remote_url": remote_url})
    chosen_images = []
    if local_paths:
        try:
            chosen_images = await run_in_threadpool(_read_chosen_images, config, local_paths)
        except FileNotFoundError:
            return _chosen_image_changed_response()
        except Exception as error:
            return await save_failed(error)
    actor = getattr(request.state, "current_actor", None)
    repository = AlbumAdditionalArtworkRepository(config)
    selection = {
        "album_id": album_id, "slot": slot, "covers": covers, "account_id": getattr(actor, "account_id", None),
    }
    guard = (
        _second_artbox_guard(album_context.album_root, album_id, [str(path) for path in local_paths])
        if local_paths else None
    )
    try:
        if not chosen_images:
            artworks = await run_in_threadpool(repository.save, **selection, prepare=guard)
        else:
            artworks = await run_in_threadpool(
                _save_local_second_artbox, config, lambda: _library_state(request), repository, chosen_images,
                selection, guard,
            )
    except artbox_same_picture.SamePictureRefused as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 409))
    except user_cover_choice.ChosenImageChanged as exc:
        return _chosen_image_changed_response(exc)
    except ValueError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 400))
    except Exception as error:
        return await save_failed(error)
    return JSONResponse({"ok": True, "album_id": album_id, "additional_artworks": artworks})


@router.post("/utilities/cover-lookup/additional-artwork/remove")
async def utilities_cover_lookup_additional_artwork_remove(request: Request) -> JSONResponse:
    from music_app.services.album_additional_artworks_postgres import (
        ADDITIONAL_ARTWORK_SLOTS,
        AlbumAdditionalArtworkRepository,
    )

    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    try:
        slot = int(payload.get("slot"))
    except (TypeError, ValueError):
        slot = 0
    if slot not in ADDITIONAL_ARTWORK_SLOTS:
        return _json_response(({"ok": False, "error": "Unknown artbox"}, 400))
    _album, _context, album_id, error = await _additional_artwork_album_context(request, payload)
    if error is not None:
        return _json_response(error)
    artworks = await run_in_threadpool(
        AlbumAdditionalArtworkRepository(_app_config(request)).remove, album_id=album_id, slot=slot,
    )
    return JSONResponse({"ok": True, "album_id": album_id, "additional_artworks": artworks})


def _pasted_images_scope(request: Request, album_id: object):
    """(repository, account, album) for the requesting user's PASTED IMAGES, or an error response."""
    from music_app.services.cover_lookup_pasted_images_postgres import CoverLookupPastedImageRepository

    actor = getattr(request.state, "current_actor", None)
    account_id = getattr(actor, "account_id", None)
    if account_id is None:
        return None, ({"ok": False, "error": "Pasted images are kept only for a signed-in user."}, 403)
    resolved_album_id = _album_id({"album_id": album_id})
    if resolved_album_id is None:
        return None, ({"ok": False, "error": "Album identity is missing"}, 400)
    return (CoverLookupPastedImageRepository(_app_config(request)), int(account_id), resolved_album_id), None


def _pasted_image_bytes(data_url: str) -> bytes:
    """The bytes of a pasted image data URL; ValueError when it is not one. Its declared type is not trusted."""
    match = re.match(
        r"^data:(image/[a-z0-9.+-]+);base64,(.+)$", str(data_url or "").strip(), flags=re.IGNORECASE | re.DOTALL,
    )
    if not match:
        raise ValueError("Clipboard image format is invalid.")
    try:
        return base64.b64decode(re.sub(r"\s+", "", match.group(2)), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Clipboard image data could not be decoded.") from exc


@router.post("/utilities/cover-lookup/pasted-images/list")
async def utilities_cover_lookup_pasted_images_list(request: Request) -> JSONResponse:
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    scope, error = _pasted_images_scope(request, payload.get("album_id"))
    if error is not None:
        return _json_response(error)
    repository, account_id, album_id = scope
    items = await run_in_threadpool(repository.list_for_album, account_id=account_id, album_id=album_id)
    return JSONResponse({"ok": True, "items": items})


@router.post("/utilities/cover-lookup/pasted-images")
async def utilities_cover_lookup_pasted_images_add(request: Request) -> JSONResponse:
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    scope, error = _pasted_images_scope(request, payload.get("album_id"))
    if error is not None:
        return _json_response(error)
    repository, account_id, album_id = scope
    try:
        image = _pasted_image_bytes(str(payload.get("data_url") or ""))
        added = await run_in_threadpool(
            repository.add, account_id=account_id, album_id=album_id, image=image,
            filename=str(payload.get("filename") or ""), width=payload.get("width"), height=payload.get("height"),
        )
    except ValueError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 400))
    return JSONResponse({"ok": True, **added})


@router.post("/utilities/cover-lookup/pasted-images/delete")
async def utilities_cover_lookup_pasted_images_delete(request: Request) -> JSONResponse:
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    scope, error = _pasted_images_scope(request, payload.get("album_id"))
    if error is not None:
        return _json_response(error)
    repository, account_id, album_id = scope
    deleted = await run_in_threadpool(
        repository.delete, account_id=account_id, album_id=album_id, image_id=str(payload.get("image_id") or ""),
    )
    return JSONResponse({"ok": True, "deleted": deleted})


@router.get("/utilities/cover-lookup/pasted-images/{album_id}/{image_id}")
async def utilities_cover_lookup_pasted_image(request: Request, album_id: str, image_id: str) -> Response:
    from music_app.services.cover_lookup_pasted_images_postgres import PASTED_IMAGE_MIME_TYPES

    scope, error = _pasted_images_scope(request, album_id)
    if error is not None:
        return _json_response(error)
    repository, account_id, resolved_album_id = scope
    stored = await run_in_threadpool(
        repository.read_image, account_id=account_id, album_id=resolved_album_id, image_id=image_id,
    )
    if stored is None or stored[1] not in PASTED_IMAGE_MIME_TYPES:
        return _json_response(({"ok": False, "error": "This pasted image is no longer kept."}, 404))
    image, mime_type = stored
    # Owner (11-29): no-store like every private answer (the boundary's policy); the server keeps it 7 days.
    return Response(image, media_type=mime_type, headers={"X-Content-Type-Options": "nosniff"})


@router.post("/utilities/cover-lookup/pasted-image-save")
async def utilities_cover_lookup_pasted_image_save(request: Request) -> JSONResponse:
    # Owner 2026-11-17: covers are never edited on TV, provider covers included.
    if client_surface_from_request(request) == "tv":
        return _json_response(({"ok": False, "error": "Cover changes are unavailable on TV."}, 403))
    config = _app_config(request)
    logger = _app_logger(request)
    library_state = _library_state(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    album, album_error = _require_album_payload(payload)
    if album_error is not None:
        return _json_response(album_error)
    data_url = str(payload.get("data_url") or "").strip()
    pasted_image_id = str(payload.get("pasted_image_id") or "").strip()
    pasted_scope, _scope_error = _pasted_images_scope(request, _album_id(album or {}))
    if not data_url and pasted_image_id and pasted_scope is not None:
        repository, account_id, album_id = pasted_scope
        stored = await run_in_threadpool(
            repository.read_image, account_id=account_id, album_id=album_id, image_id=pasted_image_id,
        )
        if stored is None:
            return _json_response(({"ok": False, "error": "This pasted image is no longer kept."}, 404))
        data_url = f"data:{stored[1]};base64,{base64.b64encode(stored[0]).decode('ascii')}"
    if not data_url:
        return _json_response(({"ok": False, "error": "Clipboard image payload is missing"}, 400))
    album, album_context = await _resolve_album_payload_context(config, album or {})
    if album_context is None:
        return _json_response(({"ok": False, "error": "Album root could not be resolved"}, 400))
    # The ordered-selection check runs inside the save's transaction (_save_pasted_cover), not as a read before it;
    # a saved selection of at most one cover gives way to this single-cover save first, as on main.
    demote_error = await _demote_single_ordered_cover_selection(config, album_context.track_paths)
    if demote_error is not None:
        return demote_error
    cover_state = await _selected_cover_inventory_state(
        config, library_state, album_context.track_paths,
    )
    outcome = await run_in_threadpool(_save_pasted_cover, config, logger, cover_state, album_context, data_url)
    if isinstance(outcome, Response):
        return outcome
    (saved_cover_path, created_backup_path, cover_revision, updated_albums, updated_problematic_album,
     matched_existing) = outcome
    # Saved as the album cover, the pasted image is no longer one of the user's PASTED IMAGES: forget it at once,
    # so a lookup reopened meanwhile does not list it, and say so when it could not be forgotten.
    pasted_image_kept = pasted_scope is not None and not await run_in_threadpool(
        _forget_saved_pasted_image, logger, pasted_scope, data_url,
    )
    written_paths = [saved_cover_path, *([created_backup_path] if created_backup_path else [])]
    inventory_worker = getattr(request.app.state, "local_cover_inventory", None)
    if inventory_worker is not None:
        try:
            await run_in_threadpool(inventory_worker.invalidate_paths, written_paths)
        except Exception as error:
            await log_caught_off_event_loop(
                logger.exception, "Local cover inventory invalidation failed after pasted cover save committed",
                error=error,
            )
            schedule_retry = getattr(
                inventory_worker,
                "schedule_invalidation_retry",
                None,
            )
            if callable(schedule_retry):
                try:
                    await run_in_threadpool(schedule_retry, written_paths)
                except Exception as error:
                    await log_caught_off_event_loop(
                        logger.exception, "Failed to schedule local cover inventory invalidation retry", error=error,
                    )
    task_id = str(payload.get("task_id") or "").strip()
    try:
        if task_id:
            task_payload = await run_in_threadpool(read_cover_lookup_task, task_id, config=config)
            actioned_task = (
                await run_in_threadpool(
                    mark_cover_lookup_task_notification_action_taken,
                    task_id,
                    config=config,
                )
                if _cover_lookup_task_track_paths(task_payload or {})
                == album_context.track_paths
                else None
            )
            actioned_tasks = [actioned_task] if actioned_task is not None else []
        else:
            actioned_tasks = await run_in_threadpool(
                mark_cover_lookup_notifications_action_taken_for_track_paths,
                album_context.track_paths,
                config=config,
            )
    except Exception as error:
        await log_caught_off_event_loop(
            logger.exception, "Failed to reconcile pasted cover with lookup notifications", error=error)
        actioned_tasks = []
    return JSONResponse(
        {
            "ok": True,
            "selected_cover_path": str(saved_cover_path),
            "cover_revision": cover_revision,
            "replaced_cover_backup": _replaced_cover_backup_payload(created_backup_path),
            # The album file holding the same artwork, which the lookup scrolls to and highlights.
            "matched_cover_path": str(saved_cover_path) if matched_existing else None,
            "updated_albums": updated_albums,
            "updated_album": updated_albums[0] if updated_albums else None,
            "updated_problematic_album": updated_problematic_album,
            "notification_action_taken_task_ids": [
                str(task.get("id") or "") for task in actioned_tasks
            ],
            **({"pasted_image_kept": True} if pasted_image_kept else {}),
        }
    )


def _forget_saved_pasted_image(logger, pasted_scope, data_url: str, *, attempts: int = 2) -> bool:
    """Delete the kept copy of a pasted image just saved as the cover; True once it is gone."""
    repository, account_id, album_id = pasted_scope
    image_id = hashlib.sha256(_pasted_image_bytes(data_url)).hexdigest()
    for attempt in range(attempts):
        try:
            repository.delete(account_id=account_id, album_id=album_id, image_id=image_id)
            return True
        except Exception:
            logger.exception("Failed to forget a pasted image saved as the album cover (attempt %s)", attempt + 1)
    return False


_PASTED_COVER_SAVE_FAILED = "Pasted cover art could not be saved. Try again."


def _save_pasted_cover(
    config: dict[str, object],
    logger: logging.Logger,
    cover_state: dict[str, object],
    album_context: CoverAlbumContext,
    data_url: str,
) -> Response | tuple[Path, Path | None, str, list[dict[str, object]], dict[str, object] | None]:
    """Saves the pasted image as the album cover, off the event loop; names any backup it made.

    cover.jpg is written inside the save's transaction, after the writer's checks: an album saved
    through the ordered selection is refused before the file is touched, so its covers are never
    replaced, not even for a moment. Only the image's own problems (format, encoding, unreadable)
    reach the client as written; any other failure answers a fixed message and is logged here, so
    no path or database detail leaves the server.
    """
    try:
        prepared_bytes = prepare_pasted_cover_bytes(data_url)
    except ValueError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 400))
    try:
        file = plan_user_cover_file(album_context.album_root, prepared_bytes)
        saved_cover_path, cover_revision = file.path, file.revision
        persist = partial(
            persist_cover_selection_for_tracks,
            album_context.track_paths,
            config=config,
            logger=logger,
            selected_local_cover_source_path=saved_cover_path,
            cover_selection_origin="user",
            explicit_selection=True,
            accepted_order="now",  # nothing makes this save wait between its request and its commit
        )
        promotion = run_serialized_cover_selection(
            album_context.album_root, partial(save_user_cover_file, file, persist, library_state=cover_state))
    except user_cover_choice.ChosenImageChanged as exc:
        return _chosen_image_changed_response(exc)
    except OrderedCoverSelectionConflict:
        # The album was saved through the ordered selection: refused before cover.jpg was written.
        return _ordered_cover_selection_conflict_response()
    except Exception:
        LOGGER.exception("Pasted cover art could not be saved.")
        return _json_response(({"ok": False, "error": _PASTED_COVER_SAVE_FAILED}, 500))
    if promotion is None:
        # The writer's own guards (another album's or a newer choice) left the album as it was.
        return _chosen_image_changed_response()
    try:
        updated_albums, updated_problematic_album = apply_cover_path_for_tracks(
            album_context.track_paths,
            saved_cover_path,
            config=config,
            logger=logger,
            library_state=cover_state,
            cover_revision=cover_revision,
            selected_local_cover_source_path=saved_cover_path,
            schedule_cache_update=False,
        )
    except Exception:
        LOGGER.exception("Pasted cover selection was persisted, but runtime state could not be finalized.")
        return _json_response(({
            "ok": False, "persisted": True,
            "error": "Cover selection was persisted, but finalization failed. Reload the app.",
        }, 500))
    return (
        saved_cover_path, promotion.reserve_artifact, cover_revision, updated_albums, updated_problematic_album,
        promotion.matched_existing,
    )


@router.post("/utilities/cover-lookup/save-remote")
async def utilities_cover_lookup_save_remote(request: Request) -> JSONResponse:
    started_at = perf_counter()
    phase_ms: dict[str, float] = {}
    # Owner 2026-11-17: covers are never edited on TV, provider covers included.
    if client_surface_from_request(request) == "tv":
        return _json_response(({"ok": False, "error": "Cover changes are unavailable on TV."}, 403))
    config = _app_config(request)
    logger = _app_logger(request)
    library_state = _library_state(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    album, album_error = _require_album_payload(payload)
    if album_error is not None:
        return _json_response(album_error)
    task_id = str(payload.get("task_id") or "").strip()
    candidate_id = str(payload.get("candidate_id") or "").strip()
    snapshot_generation = str(payload.get("snapshot_generation") or "").strip()
    client_surface = client_surface_from_request(request)
    if not task_id and snapshot_generation:
        try:
            task_id = UUID(snapshot_generation).hex
        except ValueError:
            pass
    task_payload = (
        cover_lookup_result(task_id) if client_surface == "tv" and snapshot_generation
        else await run_in_threadpool(read_cover_lookup_task, task_id, config=config)
    )
    if not task_payload and task_id:
        try:
            normalized_task_id = UUID(task_id).hex
        except ValueError:
            normalized_task_id = ""
        if normalized_task_id:
            task_payload = (
                cover_lookup_result(normalized_task_id) if client_surface == "tv" and snapshot_generation
                else await run_in_threadpool(read_cover_lookup_task, normalized_task_id, config=config)
            )
            if task_payload:
                task_id = normalized_task_id
        if not task_payload and not (client_surface == "tv" and snapshot_generation):
            task_payload = await run_in_threadpool(
                load_cover_lookup_notification,
                dict(config),
                task_id,
            ) or {}
    task_payload = task_payload or {}
    task_track_paths = _cover_lookup_task_track_paths(task_payload)
    album, album_context = await _resolve_album_payload_context(
        config,
        album or {},
        fallback_track_paths=task_track_paths,
    )
    if album_context is None:
        return _json_response(({"ok": False, "error": "Album root could not be resolved"}, 400))
    # An album saved through the ordered selection changes its artwork only through that selection.
    preflight_error = await _legacy_cover_save_preflight(config, album_context.track_paths)
    if preflight_error is not None:
        return preflight_error
    selected_match = None
    notification_action_taken = is_terminal_cover_lookup_task(task_payload)
    if task_payload:
        repository, album_id, identity_error = await run_in_threadpool(
            _resolved_snapshot_album_context,
            config,
            album or {},
            album_context.track_paths,
        )
        if identity_error is not None:
            return _json_response(identity_error)
        if not _task_matches_album_context(
            task_payload,
            track_paths=album_context.track_paths,
            album_id=album_id,
            album_key=str(
                (album or {}).get("key") or (album or {}).get("album_ref") or ""
            ),
        ):
            split_response = await _cover_lookup_album_split_response(
                config,
                _cover_lookup_task_track_paths(task_payload),
                (album or {}).get("_identity_split_choices"),
            )
            if not _is_valid_split_choice(album or {}, split_response, album_id):
                return _json_response(
                    ({"ok": False, "error": "Lookup task does not belong to this album"}, 409)
                )
        matches = (
            task_payload.get("possible_matches")
            if isinstance(task_payload.get("possible_matches"), list)
            else []
        )
        selected_match = next(
            (
                item
                for item in matches
                if isinstance(item, dict) and str(item.get("id") or "") == candidate_id
            ),
            None,
        )
        if (
            selected_match is not None
            and snapshot_generation
            and not _same_cover_lookup_generation(task_payload.get("search_generation"), snapshot_generation)
            and _retained_prior_run_match(task_payload, candidate_id) is not None
        ):
            # FTC-COVERS-031: the choice came from the reused task's earlier, finished run, so it reads Art
            # chosen although the task's newer run is still searching.
            notification_action_taken = True
    if selected_match is None and snapshot_generation:
        repository, album_id, identity_error = await run_in_threadpool(
            _resolved_snapshot_album_context,
            config,
            album or {},
            album_context.track_paths,
        )
        if identity_error is not None:
            return _json_response(identity_error)
        try:
            candidate_snapshot = await run_in_threadpool(repository.get_for_album_context, album_id=int(album_id))
        except Exception:
            return _json_response(
                ({"ok": False, "error": "Saved cover candidates are unavailable"}, 503)
            )
        if not isinstance(candidate_snapshot, Mapping):
            return _json_response(
                ({"ok": False, "error": "Saved cover candidate generation was not found"}, 404)
            )
        newer_generation = not _same_cover_lookup_generation(
            candidate_snapshot.get("search_generation"),
            snapshot_generation,
        )
        snapshot_candidates = candidate_snapshot.get("candidates")
        notification_action_taken = is_terminal_cover_lookup_task(candidate_snapshot)
        selected_match = None if newer_generation else next(
            (
                dict(item)
                for item in snapshot_candidates
                if isinstance(item, Mapping)
                and str(item.get("id") or "") == candidate_id
            ),
            None,
        ) if isinstance(snapshot_candidates, list) else None
        if newer_generation:
            # FTC-COVERS-031: a repeated search reuses the album's task, and its newer generation retains the
            # earlier generation's cards as the task's retained prefix. A choice from the earlier generation saves
            # on that task when the task still retains it; a candidate id alone never crosses generations.
            owner_task_id = cover_lookup_task_id_for_generation(
                str(candidate_snapshot.get("search_generation") or "")
            )
            owner_payload = (
                await run_in_threadpool(read_cover_lookup_task, owner_task_id, config=config)
                if owner_task_id else {}
            )
            if owner_payload and _task_matches_album_context(
                owner_payload,
                track_paths=album_context.track_paths,
                album_id=album_id,
                album_key=str((album or {}).get("key") or (album or {}).get("album_ref") or ""),
            ):
                selected_match = _retained_prior_run_match(owner_payload, candidate_id)
            if selected_match is None:
                return _json_response(
                    ({"ok": False, "error": "Saved cover candidate generation was not found"}, 404)
                )
            task_id, task_payload = owner_task_id, owner_payload
            # The retained prefix comes from the task's earlier run, which had finished: a choice from a completed
            # lookup reads Art chosen, as it did before the task was reused.
            notification_action_taken = True
    if (selected_match and client_surface == "tv"
            and not is_provider_lookup_match(selected_match)):
        return _json_response(({"ok": False, "error": "Only provider cover candidates can be selected on TV."}, 403))
    if selected_match and not task_payload:
        task_id, _cancel_event = await run_in_threadpool(
            create_cover_lookup_task,
            dict(album or {}),
            album_context.track_paths,
            internal=True,
            config=config,
            preferred_task_id=task_id,
        )
        task_payload = cover_lookup_result(task_id)
    if not task_payload:
        return _json_response(_task_not_found_response("Lookup task"))
    if not selected_match:
        return _json_response(({"ok": False, "error": "Selected remote candidate was not found"}, 404))
    if not is_remote_cover_candidate_selectable(
        art_kind=selected_match.get("art_kind"),
    ):
        return _json_response(
            (
                {
                    "ok": False,
                    "error": "This remote image is preview-only and cannot be selected as the album cover",
                },
                400,
            )
        )
    if str(selected_match.get("art_kind") or "cover") != "cover":
        selected_match = {
            **selected_match,
            "display_only": str(selected_match.get("source") or "").strip().casefold()
            in DISPLAY_ONLY_REMOTE_SOURCES,
        }
    save_generation = uuid4().hex
    phase_ms["read"] = round((perf_counter() - started_at) * 1000, 2)
    with _cover_save_step(phase_ms, "order"):
        accepted_order = await run_in_threadpool(_accept_cover_save, config)  # before the download makes it wait
    with _cover_save_step(phase_ms, "task"):
        await run_in_threadpool(
            update_cover_lookup_task,
            task_id,
            config=config,
            **{
                **dict(task_payload),
                "status": "running",
                "progress": 92,
                "progress_label": "Saving selected cover art...",
                "selected_candidate_id": candidate_id,
                "save_generation": save_generation,
                "result_kind": "",
                "finished_at": None,
                "updated_albums": [],
                "updated_problematic_album": None,
                "notification_completed_at": str(
                    task_payload.get("notification_completed_at")
                    or task_payload.get("finished_at")
                    or ""
                ).strip(),
                "message": "Saving selected cover art...",
                "job_contract": build_cover_lookup_job_contract("save_remote_selection"),
            },
        )
    response_task_payload = serialize_cover_lookup_task_payload(
        cover_lookup_result(task_id)
    )
    def persist_authoritative_cover_selection(track_paths, cover_path, *, commit_guard=None, **changes):
        def commit_cover_selection(commit_action):
            commit = partial(state_service.run_authoritative_cover_commit_for_state, library_state, commit_action)
            # A file write belongs before the runtime lock, inside the save's transaction.
            return commit() if commit_guard is None else commit_guard(commit)

        return persist_cover_selection_for_tracks(
            track_paths,
            cover_path,
            **changes,
            commit_guard=commit_cover_selection,
            accepted_order=accepted_order,
        )

    with _cover_save_step(phase_ms, "queue"):
        await run_in_threadpool(
            queue_cover_lookup_save_remote_task,
            task_id,
            album_context.album_root,
            album_context.track_paths,
            candidate_id,
            selected_match,
            config=config,
            logger=logger,
            library_state=library_state,
            user_agent=str(config["MUSICBRAINZ_USER_AGENT"]),
            save_generation=save_generation,
            cover_selection_origin="user",
            notification_action_taken=notification_action_taken,
            apply_cover_selection_for_tracks=apply_cover_path_for_tracks,
            persist_cover_selection_for_tracks=persist_authoritative_cover_selection,
            accepted_order=accepted_order,
        )
    LOGGER.info("Cover save accepted %s", json.dumps({
        "elapsed_ms": round((perf_counter() - started_at) * 1000, 2), "phase_ms": phase_ms,
    }))
    return JSONResponse(
        {
            "ok": True,
            "queued": True,
            "optimistic_cover_path": ""
            if bool(selected_match.get("display_only"))
            else str(album_context.album_root / "cover.jpg"),
            "optimistic_remote_url": str(selected_match.get("url") or ""),
            "optimistic_remote_thumbnail_url": str(
                selected_match.get("thumbnail_url") or selected_match.get("url") or ""
            ),
            "optimistic_remote_source": str(selected_match.get("source") or ""),
            "optimistic_remote_source_label": str(selected_match.get("source_label") or ""),
            "optimistic_remote_album_url": str(selected_match.get("album_url") or ""),
            "optimistic_remote_width": int(selected_match.get("width") or 0),
            "optimistic_remote_height": int(selected_match.get("height") or 0),
            # A linked-only cover writes no file: Cover Look Up reopens with this as its REMOTE card at once.
            "optimistic_remote_cover": saved_remote_cover_payload({
                "remote_cover_url": selected_match.get("url"),
                "remote_cover_thumbnail_url": selected_match.get("thumbnail_url"),
                "remote_cover_source": selected_match.get("source"),
                "remote_cover_source_label": selected_match.get("source_label"),
                "remote_cover_album_url": selected_match.get("album_url"),
                "remote_cover_width": selected_match.get("width"),
                "remote_cover_height": selected_match.get("height"),
            }) if bool(selected_match.get("display_only")) else None,
            "task": response_task_payload,
        }
    )


@router.post("/utilities/cover-lookup/add-remote")
async def utilities_cover_lookup_add_remote(request: Request) -> JSONResponse:
    history_scope = await history_scope_for_request(request, required=False)
    config = _app_config(request)
    logger = _app_logger(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    album, album_error = _require_album_payload(payload)
    if album_error is not None:
        return _json_response(album_error)
    task_id = str(payload.get("task_id") or "").strip()
    raw_urls = payload.get("urls")
    if not isinstance(raw_urls, list):
        return _json_response(({"ok": False, "error": "Invalid URL payload"}, 400))
    cleaned_urls = _clean_string_list(raw_urls)
    if not cleaned_urls:
        return _json_response(({"ok": False, "error": "Paste at least one URL"}, 400))
    await run_in_threadpool(
        log_app_event,
        config,
        logger,
        "Manual cover link extraction requested",
        level="info",
        artist=str((album or {}).get("album_artist") or ""),
        album=str((album or {}).get("name") or (album or {}).get("album") or ""),
        task_id=task_id,
        url_count=len(cleaned_urls),
        urls=cleaned_urls,
     history_scope=history_scope)
    album, album_context = await _resolve_album_payload_context(config, album or {})
    if album_context is None:
        return _json_response(({"ok": False, "error": "Album root could not be resolved"}, 400))
    matches = await run_in_threadpool(
        add_manual_cover_candidates_from_urls,
        cleaned_urls,
        target_artist=str((album or {}).get("album_artist") or ""),
        target_album=str((album or {}).get("name") or (album or {}).get("album") or ""),
        target_edition=str((album or {}).get("edition") or "").strip() or None,
        target_year=int((album or {}).get("year")) if isinstance((album or {}).get("year"), int) else None,
        user_agent=str(config["MUSICBRAINZ_USER_AGENT"]),
    )
    await run_in_threadpool(
        log_app_event,
        config,
        logger,
        "Manual cover link extraction completed",
        level="info",
        artist=str((album or {}).get("album_artist") or ""),
        album=str((album or {}).get("name") or (album or {}).get("album") or ""),
        task_id=task_id,
        url_count=len(cleaned_urls),
        match_count=len(matches),
     history_scope=history_scope)
    if not matches:
        return _json_response(({"ok": False, "error": "No usable cover art could be extracted from those links"}, 400))
    if not task_id:
        task_id, _cancel_event = await run_in_threadpool(
            create_cover_lookup_task,
            album or {},
            album_context.track_paths,
            config=config,
        )
    task_payload = cover_lookup_result(task_id)
    merged_matches = merge_lookup_matches(
        task_payload.get("possible_matches") if isinstance(task_payload.get("possible_matches"), list) else [],
        matches,
    )
    await run_in_threadpool(
        update_cover_lookup_task,
        task_id,
        config=config,
        possible_matches=merged_matches,
        status="completed",
        progress=100,
        progress_label="Completed",
        message="Remote matches updated from pasted links.",
        result_kind="possible-matches",
        finished_at=datetime.now(timezone.utc).isoformat(),
    )
    return JSONResponse(
        {
            "ok": True,
            "task": serialize_cover_lookup_task_payload(cover_lookup_result(task_id)),
            "gallery": await _serialize_cover_gallery_from_asgi(
                request,
                album_context.album_root,
                album_context.track_paths,
                task_id,
            ),
        }
    )


@router.get("/utilities/cover-lookup/remote-image")
async def utilities_cover_lookup_remote_image(request: Request) -> Response:
    image_url = str(request.query_params.get("url") or "").strip()
    if not image_url:
        return _json_response(({"ok": False, "error": "Missing remote image URL"}, 400))
    config = _app_config(request)
    if request.query_params.get("size") == str(REMOTE_COVER_PREVIEW_EDGE):
        payload, mime_type = await run_in_threadpool(
            remote_cover_card_preview, image_url, config=config, fetch=fetch_remote_cover_bytes
        )
    else:
        payload, mime_type = cached_remote_cover_image(image_url) or (None, None)
        if payload is None:
            payload, mime_type = await run_in_threadpool(
                fetch_remote_cover_bytes,
                image_url,
                config=config,
                user_agent=str(config["MUSICBRAINZ_USER_AGENT"]),
            )
            if payload is not None:
                remember_remote_cover_image(image_url, payload, mime_type)
    if payload is None:
        return _json_response(({"ok": False, "error": "Failed to load remote image"}, 502))
    return Response(payload, media_type=mime_type, headers={
        "Cache-Control": "private, max-age=3600",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "X-Content-Type-Options": "nosniff",
    })


@router.post("/utilities/fetch-cover")
async def utilities_fetch_cover(request: Request) -> JSONResponse:
    history_scope = await history_scope_for_request(request, required=False)
    config = _app_config(request)
    logger = _app_logger(request)
    library_state = _library_state(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    album, album_error = _require_album_payload(payload)
    if album_error is not None:
        return _json_response(album_error)
    requested_track_paths, track_error = _require_album_track_paths(album)
    if track_error is not None:
        return _json_response(track_error)
    return await run_in_threadpool(_utilities_fetch_cover_response, library_state, config, logger, requested_track_paths, history_scope, album)


def _utilities_fetch_cover_response(
    library_state: dict[str, object],
    config: dict[str, object],
    logger: logging.Logger,
    requested_track_paths: set[str],
    history_scope: HistoryScope | None,
    album: JsonDict | None,
) -> JSONResponse:
    try:
        result = state_service.refresh_cover_artwork_for_track_paths_for_state(
            library_state,
            config,
            logger,
            requested_track_paths or set(),
            force_search=True,
        )
    except Exception as exc:
        log_app_event(
            config,
            logger,
            "Cover art update failed",
            level="error",
            history=True,
            artist=str((album or {}).get("album_artist") or ""),
            album=str((album or {}).get("name") or (album or {}).get("album") or ""),
            error=str(exc),
            mode="manual",
         history_scope=history_scope)
        return _json_response(({"ok": False, "error": str(exc)}, 500))
    # The album as Postgres holds it after the pass, read by the requested track paths (audit 2026-12-09).
    repository = PostgresLibraryBrowseRepository(config)
    updated_albums = repository.build_album_payloads_by_track_paths(requested_track_paths or set())
    updated_problematic_album = repository.build_problematic_album_payload_by_track_paths(
        requested_track_paths or set(),
    )
    job_results = result.get("job_results") if isinstance(result, dict) else []
    return JSONResponse(
        {
            "ok": True,
            "mode": "manual-single",
            "force_search_used": True,
            "processed_count": int(result.get("processed") or 0),
            "downloaded_count": int(result.get("downloaded") or 0),
            "skipped_count": int(result.get("skipped") or 0),
            "failed_count": int(result.get("failed") or 0),
            "job_result": job_results[0] if isinstance(job_results, list) and job_results else None,
            "job_results": job_results if isinstance(job_results, list) else [],
            "updated_album": updated_albums[0] if updated_albums else None,
            "updated_albums": updated_albums,
            "updated_problematic_album": updated_problematic_album,
        }
    )


@router.post("/utilities/fetch-covers-unsuccessful")
async def utilities_fetch_covers_unsuccessful(request: Request) -> JSONResponse:
    history_scope = await history_scope_for_request(request, required=False)
    config = _app_config(request)
    logger = _app_logger(request)
    library_state = _library_state(request)
    payload = await _json_payload(request)
    force_search = bool(payload.get("force_search")) if isinstance(payload, dict) else False
    try:
        start_result = await run_in_threadpool(
            start_manual_cover_refresh_request,
            cache_lock=state_service._CACHE_LOCK,
            config=config,
            logger=logger,
            get_state=lambda: library_state,
            get_file_cache_snapshot=lambda: state_service.unsuccessful_cover_candidate_entries(config),
            submit_cover_job=state_service._COVER_EXECUTOR.submit,
            refresh_unsuccessful_cover_artwork=(
                lambda *, force_search, prepared: state_service.refresh_unsuccessful_cover_artwork_for_state(
                    library_state,
                    config,
                    logger,
                    force_search=force_search,
                    prepared=prepared,
                )
            ),
            force_search=force_search,
            defer_preparation=True,
        )
    except Exception as exc:
        await run_in_threadpool(
            log_app_event,
            config,
            logger,
            "Cover art bulk update failed",
            level="error",
            history=True,
            error=str(exc),
            mode="manual-bulk",
         history_scope=history_scope)
        return _json_response(({"ok": False, "error": str(exc)}, 500))
    return JSONResponse(
        {
            "ok": True,
            "mode": "manual-bulk",
            "started": bool(start_result.get("started")),
            "already_running": bool(start_result.get("already_running")),
            "queued_after_indexing": bool(start_result.get("queued_after_indexing")),
            "queued_count": int(start_result.get("queued_count") or 0),
            "current_folder": str(start_result.get("current_folder") or ""),
            "force_search_used": force_search,
            "processed_count": 0,
            "downloaded_count": 0,
            "skipped_count": 0,
            "failed_count": 0,
            "job_results": [],
            "job_result_summary": [],
        }
    )


@router.post("/utilities/cancel-cover-scan")
async def utilities_cancel_cover_scan(request: Request) -> JSONResponse:
    # Off the event loop: the lock may be held, and in worker mode the cancel is queued for the worker.
    status = await run_in_threadpool(
        cancel_cover_refresh_status, get_state=lambda: _library_state(request), cache_lock=state_service._CACHE_LOCK,
    )
    return JSONResponse({"ok": True, **status})
