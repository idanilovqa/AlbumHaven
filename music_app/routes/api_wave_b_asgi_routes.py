from __future__ import annotations

from music_app.services.album_ratings_postgres import PostgresAlbumRatingsService
from music_app.services.app_logging import log_caught_off_event_loop
from music_app.services.log_history import HistoryScope, history_scope_for_request

from music_app.services.loop_request_scope import saved_loop_scope
from music_app.services.loops import project_loop_for_client, project_loop_order_for_client
from music_app.services.loops import probe_loop_source_duration
from music_app.services.saved_loops_postgres import LoopOrderError
import math
import logging

import mimetypes
import uuid
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from music_app.routes.playback_control_asgi import (
    ListenOwnerMismatch,
    require_listen_write_authority,
    require_playback_claim,
    resolve_listen_track,
)
from music_app.services.lastfm import get_saved_lastfm_session, get_lastfm_total_scrobbles
from music_app.services.lastfm_listens import MOST_KEYS, read_gallery_listens
from music_app.services.lastfm_visits import note_visit

from music_app.routes.api_loop_helpers import (
    parse_pitch_semitones,
    parse_required_loop_id,
    resolve_loop_creation_source,
    validate_loop_create_payload,
)
from music_app.routes.api_integration_helpers import (
    MAX_LOCAL_PLAYLIST_ANALYZE_BYTES,
    build_foobar_asset_url,
    resolve_foobar_asset,
)
from music_app.routes.web_asgi import _etag_matches, _not_modified_response, _not_modified_since_matches
from music_app.services.app_logging import log_app_event
from music_app.services.client_surfaces import resolve_client_surface_class
from music_app.services.capability_ui import is_current_library_owner
from music_app.services.cue_corrections import CueCorrectionError, CueCorrectionService
from music_app.services.foobar_integrations import build_foobar_help_payload, build_foobar_integration_payload
from music_app.services.lastfm import (
    LastfmError,
    authenticate_lastfm,
    build_lastfm_status,
    clear_lastfm_settings,
    get_lastfm_user_timezone,
    lastfm_api_enabled,
    save_lastfm_featured_place,
    save_lastfm_user_timezone,
    scrobble_track,
    update_now_playing,
)
from music_app.services import lastfm_matches
from music_app.services.lastfm_history_import import (
    history_import_status, refresh_for_visit, request_history_import, resume_after_connecting, save_love_choices,
)
from music_app.services.lastfm_love_sync import forget_love_changes
from music_app.services.lastfm_listen_sync import has_heard_scrobble_threshold
from music_app.services.lastfm_retry import (
    lastfm_submission_status,
    pending_scrobble_count,
    request_lastfm_reconnect_retry,
    request_lastfm_submission,
)
from music_app.services.lastfm_sync_bridge import (
    build_lastfm_integration_status,
    record_playback_session_complete,
)
from music_app.services.library_roots import resolve_configured_media_path
from music_app.services.listen_history import (
    append_listen_history_entry,
    build_listen_history_status_counts,
    count_scrobbled_listen_history_entries,
    is_meaningful_listen_session,
    update_listen_history_entry,
)
from music_app.services.local_playlist_imports import (
    LOCAL_PLAYLIST_IMPORT_ANALYZE_ROUTE,
    LOCAL_PLAYLIST_IMPORT_EXECUTE_ROUTE,
    analyze_local_playlist_upload,
    build_local_playlist_import_integration_payload,
    is_supported_local_playlist_filename,
    supported_local_playlist_extensions,
)
from music_app.services.loops import (
    add_loop,
    build_loop_item,
    create_loop_file,
    create_pitch_preview_file,
    delete_loop,
    get_loop,
    load_loops,
    reorder_loops,
    resolve_loop_media_path,
)
from music_app.services.playback_session_payloads import normalize_playback_track_payload
from music_app.services.playback_references import PlaybackContractError, PlaybackReferenceService
from music_app.services.track_preferences import (
    build_track_preference_overlay_lookup,
    default_track_preference_overlay,
    save_track_preference,
)
from music_app.services.policy_asgi import allowed_actions_for_request, require_action


router = APIRouter()

JsonDict = dict[str, object]
ResponseValue = JsonDict | tuple[JsonDict, int]

_PLAYLIST_MUTATION_ERROR = "Playlist mutations land on the dedicated /playlists route family in later phases."


def _app_config(request: Request):
    return request.app.state.config


def _app_logger(request: Request):
    return getattr(request.app.state, "logger", logging.getLogger("music_app.asgi.wave_b"))


def _library_state(request: Request) -> dict[str, object]:
    return request.app.state.library_state


def _first_query_value(request: Request, key: str) -> str | None:
    values = request.query_params.getlist(key)
    if not values:
        return None
    return values[0]


def _client_surface_class_from_asgi(request: Request) -> str:
    requested_value = (
        _first_query_value(request, "client_surface")
        or _first_query_value(request, "client_surface_class")
        or request.headers.get("X-Album-Haven-Client-Surface")
        or request.headers.get("X-Album-Haven-Client-Surface-Class")
    )
    return resolve_client_surface_class(requested_value)


def _resolve_track_preference_ref(request: Request, payload: dict[str, object]) -> str:
    media_ref = str(payload.get("media_ref") or "").strip()
    if media_ref:
        service = PlaybackReferenceService({
            **request.app.state.config,
            **request.app.state.auth_policy_config,
        })
        resolved = service.resolve_resume_library_paths(
            request.state.current_actor,
            [media_ref],
        )
        track_ref = str(resolved.get(media_ref) or "").strip()
        if not track_ref:
            raise PlaybackContractError(403)
        return track_ref

    track_ref = str(payload.get("track_ref") or "").strip()
    if track_ref and is_current_library_owner(request.state.current_actor) and allowed_actions_for_request(
        request, ("library.paths.read",),
    ).as_payload().get("library.paths.read") is True:
        return track_ref
    if track_ref:
        raise PlaybackContractError(403)
    return ""


async def _json_payload(request: Request) -> JsonDict | None:
    try:
        payload = await request.json()
    except Exception:
        if _is_json_media_type(request.headers.get("content-type", "")):
            return None
        payload = {}
    return payload if isinstance(payload, dict) else None


def _is_json_media_type(content_type: str) -> bool:
    media_type = content_type.partition(";")[0].strip().lower()
    if media_type == "application/json":
        return True
    type_name, separator, subtype = media_type.partition("/")
    return type_name == "application" and bool(separator) and subtype.endswith("+json")


def _json_response(value: ResponseValue) -> JSONResponse:
    if isinstance(value, tuple):
        payload, status_code = value
        return JSONResponse(payload, status_code=status_code)
    return JSONResponse(value)


@router.get("/utilities/cue-editor")
async def utilities_cue_editor(request: Request) -> JSONResponse:
    await require_action("library.files.edit_tags")(request)
    try:
        payload = await run_in_threadpool(
            CueCorrectionService(_app_config(request)).load_editor,
            actor=request.state.current_actor,
            cue_segment_ref=request.query_params.get("cue_segment_ref"),
        )
    except CueCorrectionError as error:
        return JSONResponse({"ok": False, "error": str(error)}, status_code=400)
    return JSONResponse({"ok": True, **payload}, headers={"Cache-Control": "no-store"})


@router.post("/utilities/cue-corrections")
async def utilities_cue_corrections(request: Request) -> JSONResponse:
    await require_action("library.files.edit_tags")(request)
    payload = await _json_payload(request)
    if payload is None:
        return JSONResponse({"ok": False, "error": "Invalid payload"}, status_code=400)
    action = payload.pop("action", None)
    service = CueCorrectionService(_app_config(request))
    try:
        if action == "apply":
            result = await run_in_threadpool(
                service.apply,
                actor=request.state.current_actor,
                payload=payload,
            )
        elif action == "restore":
            result = await run_in_threadpool(
                service.restore,
                actor=request.state.current_actor,
                cue_segment_ref=payload.get("cue_segment_ref"),
                kind=payload.get("kind"),
            )
        else:
            raise CueCorrectionError("Invalid CUE correction action.")
    except CueCorrectionError as error:
        return JSONResponse({"ok": False, "error": str(error)}, status_code=400)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


def _invalid_payload_response(error: str = "Invalid payload", status_code: int = 400) -> tuple[JsonDict, int]:
    return {"ok": False, "error": error}, status_code


def _playback_statistics(config: dict[str, Any], *, account_id: int, library_id: int) -> JsonDict | None:
    from music_app.services.listen_history import build_measured_playback_statistics
    from psycopg.errors import UndefinedColumn
    try:
        return build_measured_playback_statistics(config, account_id=account_id, library_id=library_id)
    except UndefinedColumn:
        logging.getLogger(__name__).warning("Playback statistics unavailable: database migration required.")
        return None


def _enrich_lastfm_status(config: dict[str, Any], status: JsonDict, *, account_id=None, library_id=None) -> JsonDict:
    if account_id is not None:
        return {**status, **build_listen_history_status_counts(config, account_id=account_id, library_id=library_id),
                "playback_statistics": _playback_statistics(config, account_id=account_id, library_id=library_id)}
    return build_lastfm_integration_status(
        config,
        base_status=status,
        listen_history_count=count_scrobbled_listen_history_entries(config),
        pending_scrobble_count=pending_scrobble_count(config),
    )


def _build_integrations_payload(config: dict[str, Any], *, account_id=None, library_id=None) -> JsonDict:
    if account_id is not None:
        lastfm = _enrich_lastfm_status(config, build_lastfm_status(config, account_id=account_id), account_id=account_id, library_id=library_id)
        return {"ok": True, "integrations": [lastfm, build_foobar_integration_payload(build_help_url=lambda: "/utilities/integrations/foobar/help", build_asset_url=build_foobar_asset_url), _build_local_playlist_import_integration()]}
    history_counts = build_listen_history_status_counts(config)
    lastfm = build_lastfm_integration_status(
        config,
        base_status=build_lastfm_status(config),
        listen_history_count=history_counts["listen_history_count"],
        pending_scrobble_count=history_counts["pending_scrobble_count"],
    )
    return {
        "ok": True,
        "integrations": [
            lastfm,
            build_foobar_integration_payload(
                build_help_url=lambda: "/utilities/integrations/foobar/help",
                build_asset_url=build_foobar_asset_url,
            ),
            _build_local_playlist_import_integration(),
        ],
    }


def _build_local_playlist_import_integration() -> JsonDict:
    return build_local_playlist_import_integration_payload(
        build_analyze_url=lambda: LOCAL_PLAYLIST_IMPORT_ANALYZE_ROUTE,
        build_import_url=lambda: LOCAL_PLAYLIST_IMPORT_EXECUTE_ROUTE,
    )


def _log_lastfm_scrobble_event(
    config: dict[str, Any],
    logger: Any,
    action: str,
    *,
    level: str,
    payload: JsonDict,
    error: str = "",
    retry_count: int = 0,
    history_scope=None,
) -> None:
    log_app_event(
        config,
        logger,
        action,
        level=level,
        history=True,
        history_scope=history_scope,
        artist=str(payload.get("artist") or "").strip(),
        album=str(payload.get("album") or "").strip(),
        title=str(payload.get("title") or payload.get("track") or "").strip(),
        track_number=str(payload.get("track_number") or payload.get("trackNumber") or "").strip(),
        timestamp=str(payload.get("started_at") or payload.get("timestamp") or ""),
        error=error,
        retry_count=retry_count,
    )


def _safe_lastfm_connection_error(error: LastfmError) -> str:
    if error.error_kind == "invalid_credentials":
        return "Invalid username or password."
    if error.error_kind == "network_error":
        return "Album Haven could not reach Last.fm."
    if error.error_kind == "malformed_response":
        return "Last.fm returned an invalid response."
    return "Last.fm rejected the connection."


# The Last.fm total is a live API call (seconds over the internet). Settings >
# Integrations answers at once with the last total this server remembers (and
# whether it is still current); the page then asks for a refresh separately and
# updates only that number. The local listen counts are always fresh, and a
# scrobble recorded since the total was read (playback, retry, Submit) makes the
# remembered total stale at once.
_LASTFM_TOTAL_TTL_SECONDS = 300.0
_LASTFM_TOTAL_CACHE: dict[int, tuple[float, int, int | None]] = {}


def _lastfm_total_scrobbles(
    config: dict[str, Any], *, account_id: int, session: object, refresh: bool, scrobbled: int,
) -> tuple[int | None, bool]:
    """Return (total, current). Only ``refresh`` contacts Last.fm, and only once per window."""
    import time

    cached = _LASTFM_TOTAL_CACHE.get(int(account_id))
    now = time.monotonic()
    current = (
        cached is not None
        and now - cached[0] < _LASTFM_TOTAL_TTL_SECONDS
        and cached[1] == scrobbled
    )
    if current or not refresh:
        return (cached[2] if cached is not None else None), current
    try:
        total = get_lastfm_total_scrobbles(config, session=session)
    except LastfmError:
        return (cached[2] if cached is not None else None), False
    _LASTFM_TOTAL_CACHE[int(account_id)] = (now, scrobbled, total)
    return total, True


def _lastfm_scrobble_summary(
    config: dict[str, Any], *, account_id: int, library_id: int, session: object | None, refresh_total: bool = False,
) -> JsonDict:
    counts = build_listen_history_status_counts(
        config, account_id=account_id, library_id=library_id,
    )
    scrobbled = int(counts["listen_history_count"])
    lastfm_total, lastfm_total_current = (
        _lastfm_total_scrobbles(
            config, account_id=account_id, session=session, refresh=refresh_total, scrobbled=scrobbled,
        )
        if session is not None
        else (None, True)
    )
    return {
        "scrobbled": scrobbled,
        "pending": int(counts["pending_scrobble_count"]),
        "too_old": int(counts["too_old_scrobble_count"]),
        "lastfm_total": lastfm_total,
        "lastfm_total_current": lastfm_total_current,
        # Settings shows these beside Scrobbled, so each summary refresh brings them up to date too.
        "playback_statistics": _playback_statistics(config, account_id=account_id, library_id=library_id),
    }


def _log_lastfm_pending_submit_failure(
    config: dict[str, Any], logger: Any, history_scope: Any, error: str,
    *, summary: dict[str, int], failure_stage: str,
) -> None:
    log_app_event(
        config,
        logger,
        "Last.fm pending scrobble submission failed",
        level="error",
        history=True,
        history_scope=history_scope,
        integration="Last.fm",
        status="failed",
        failure_stage=failure_stage,
        error=error,
        attempted=int(summary.get("attempted") or 0),
        succeeded=int(summary.get("succeeded") or 0),
        failed=int(summary.get("failed") or 0),
        pending_before=int(summary.get("pending_before") or 0),
        pending_after=int(summary.get("pending_after") or 0),
    )


def _lastfm_submission_response(result: object, *, success_key: str) -> dict[str, object]:
    if result is None:
        return {"ok": True}
    sent = bool(getattr(result, "sent", False))
    succeeded = bool(getattr(result, "succeeded", False))
    return {
        "ok": succeeded,
        "sent": sent,
        success_key: succeeded,
        "outcome": str(getattr(result, "outcome", "not_sent") or "not_sent"),
        "accepted": int(getattr(result, "accepted", 0) or 0),
        "ignored": int(getattr(result, "ignored", 0) or 0),
        "ignored_code": getattr(result, "ignored_code", None),
        "message": str(getattr(result, "message", "") or ""),
    }


def _file_response(
    request: Request,
    path: Path,
    *,
    media_type: str,
    filename: str,
    as_attachment: bool,
) -> Response:
    stat_result = path.stat()
    disposition = "attachment" if as_attachment else "inline"
    response = FileResponse(
        path,
        stat_result=stat_result,
        media_type=media_type,
        filename=filename,
        content_disposition_type=disposition,
    )
    response.headers["Cache-Control"] = "public, max-age=300"

    if_none_match = request.headers.get("if-none-match")
    etag = response.headers.get("etag")
    if if_none_match and etag:
        if _etag_matches(if_none_match, etag):
            return _not_modified_response(response)
        return response

    if_modified_since = request.headers.get("if-modified-since")
    if if_modified_since and _not_modified_since_matches(if_modified_since, stat_result.st_mtime):
        return _not_modified_response(response)
    return response


def _parse_multipart_file(
    body: bytes,
    content_type: str,
    field_name: str,
) -> tuple[str, bytes] | None:
    if not body or "multipart/form-data" not in content_type.lower():
        return None
    message = BytesParser(policy=policy.default).parsebytes(
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + body
    )
    if not message.is_multipart():
        return None
    for part in message.iter_parts():
        if part.get_param("name", header="content-disposition") != field_name:
            continue
        filename = str(part.get_filename() or "").strip()
        payload = part.get_payload(decode=True) or b""
        if not filename:
            return None
        return filename, payload
    return None


async def _read_limited_body(request: Request, *, max_bytes: int) -> tuple[bytes, bool]:
    content_length = str(request.headers.get("content-length") or "").strip()
    if content_length:
        try:
            if int(content_length) > max_bytes:
                return b"", True
        except ValueError:
            pass

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            return b"", True
        chunks.append(chunk)
    return b"".join(chunks), False


def _playlist_upload_redirect_payload() -> JsonDict:
    return {
        "ok": False,
        "error": (
            "Supported local playlist files must use the separate local-playlist import flow "
            "instead of the ordinary /playlists create route."
        ),
        "import_route": LOCAL_PLAYLIST_IMPORT_EXECUTE_ROUTE,
        "analyze_route": LOCAL_PLAYLIST_IMPORT_ANALYZE_ROUTE,
        "supported_extensions": supported_local_playlist_extensions(),
    }


@router.get("/utilities/integrations")
async def utilities_integrations(request: Request) -> JSONResponse:
    config = _app_config(request)
    scope = await history_scope_for_request(request)
    result = await run_in_threadpool(_build_integrations_payload, config, account_id=scope.account_id, library_id=scope.library_id)
    # The scoped Last.fm projection already loads statistics and handles an
    # unavailable measurement schema. Reuse it instead of querying again.
    result["playback_statistics"] = next(
        (item.get("playback_statistics") for item in result.get("integrations", [])
         if item.get("key") == "lastfm"), None)
    return JSONResponse(result)


@router.get("/utilities/integrations/lastfm/scrobbles")
async def utilities_lastfm_scrobbles(request: Request) -> JSONResponse:
    config = _app_config(request)
    scope = await history_scope_for_request(request)
    # A progress read during a background submission leaves out the Last.fm total.
    progress = request.query_params.get("progress") == "1"
    session = None if progress else await run_in_threadpool(
        get_saved_lastfm_session, config, account_id=scope.account_id,
    )
    summary = await run_in_threadpool(
        _lastfm_scrobble_summary,
        config,
        account_id=scope.account_id,
        library_id=scope.library_id,
        session=session,
        refresh_total=request.query_params.get("refresh_total") == "1",
    )
    if progress:
        # A progress read never reports a total, so it says nothing about whether one is current.
        del summary["lastfm_total"]
        del summary["lastfm_total_current"]
    can_submit = allowed_actions_for_request(
        request, ("integration.lastfm.scrobbles.submit",),
    ).allows("integration.lastfm.scrobbles.submit")
    return JSONResponse({
        "ok": True, **summary, "can_submit": can_submit,
        # In worker mode a keyed read of the account's latest Submit job: off the event loop.
        "submission": await run_in_threadpool(lastfm_submission_status, scope.account_id, config=config),
    })


@router.get("/utilities/integrations/lastfm/history-import")
async def utilities_lastfm_history_import_status(request: Request) -> JSONResponse:
    scope = await history_scope_for_request(request)
    status = await run_in_threadpool(history_import_status, _app_config(request), scope.account_id)
    can_import = allowed_actions_for_request(
        request, ("integration.lastfm.history.import",),
    ).allows("integration.lastfm.history.import")
    return JSONResponse({"ok": True, **status, "can_import": can_import})


@router.post("/utilities/integrations/lastfm/history-import")
async def utilities_lastfm_history_import(request: Request) -> JSONResponse:
    """Starts the import of the signed-in person's Last.fm history and loved songs, with `rematch` has every
    stored play matched to the library again, or with `unlove_removed` or `unlove_sends` only saves those choices."""
    config = _app_config(request)
    scope = await history_scope_for_request(request)
    payload = await _json_payload(request) or {}
    if not lastfm_api_enabled(config):
        return _json_response(({"ok": False, "error": "Last.fm API credentials are not configured on the server."}, 503))
    session = await run_in_threadpool(get_saved_lastfm_session, config, account_id=scope.account_id)
    if session is None:
        return _json_response(({"ok": False, "error": "Last.fm account is not connected."}, 409))
    choices = {name: payload[name] for name in ("unlove_removed", "unlove_sends") if isinstance(payload.get(name), bool)}
    if choices:
        await run_in_threadpool(save_love_choices, config, scope.account_id, choices)
    else:
        await run_in_threadpool(
            request_history_import, config, scope.account_id, scope.library_id, session.username,
            rematch=payload.get("rematch") is True,
        )
    status = await run_in_threadpool(history_import_status, config, scope.account_id)
    return JSONResponse({"ok": True, **status, "can_import": True})


def _may_choose_matches(request: Request) -> bool:
    action = "integration.lastfm.history.import"
    return allowed_actions_for_request(request, (action,)).allows(action)


@router.get("/utilities/lastfm/matches/summary")
async def utilities_lastfm_matches_summary(request: Request) -> JSONResponse:
    scope = await history_scope_for_request(request)
    numbers = await run_in_threadpool(lastfm_matches.summary, _app_config(request), scope.account_id)
    no_count = await run_in_threadpool(lastfm_matches.no_count_numbers, _app_config(request), scope.library_id)
    return JSONResponse({**numbers, "no_count": no_count, "can_choose": _may_choose_matches(request)})


@router.get("/utilities/lastfm/matches")
async def utilities_lastfm_matches(request: Request) -> JSONResponse:
    scope = await history_scope_for_request(request)
    query = request.query_params
    try:
        page = await run_in_threadpool(
            lastfm_matches.matches_page, _app_config(request), scope.account_id, scope.library_id,
            query.get("section", ""), q=query.get("q", "")[:200], after=query.get("after", ""))
    except ValueError:
        return JSONResponse({"error": "Unknown list."}, status_code=400)
    return JSONResponse(page)


@router.get("/utilities/lastfm/matches/{name_id}/songs")
async def utilities_lastfm_match_songs(request: Request, name_id: int) -> JSONResponse:
    scope = await history_scope_for_request(request)
    found = await run_in_threadpool(
        lastfm_matches.songs_for, _app_config(request), scope.account_id, scope.library_id, name_id,
        request.query_params.get("q", "")[:200])
    return JSONResponse(found) if found else JSONResponse({"error": _NO_SUCH_MATCH}, status_code=404)


@router.put("/utilities/lastfm/matches/{name_id}/choice")
async def utilities_lastfm_choose_match(request: Request, name_id: int) -> JSONResponse:
    """The song the signed-in person chose for a Last.fm name; null says it is not in the library."""
    payload = await _json_payload(request)
    song_id = payload.get("song_id") if isinstance(payload, dict) else None
    if not isinstance(payload, dict) or "song_id" not in payload or not (
            song_id is None or type(song_id) is int and 0 < song_id < 2**63):
        return JSONResponse({"error": "Choose a song, or say that you do not have it."}, status_code=400)
    return await _change_match(request, name_id, song_id=song_id)


@router.delete("/utilities/lastfm/matches/{name_id}/choice")
async def utilities_lastfm_take_match_back(request: Request, name_id: int) -> JSONResponse:
    return await _change_match(request, name_id, song_id=None, undo=True)


_NO_SUCH_MATCH = "This song is no longer in the list."


async def _change_match(request: Request, name_id: int, *, song_id: int | None, undo: bool = False) -> JSONResponse:
    scope = await history_scope_for_request(request)
    try:
        changed = await run_in_threadpool(
            lastfm_matches.choose, _app_config(request), scope.account_id, scope.library_id, name_id, song_id, undo=undo)
    except lastfm_matches.MatchRefused as refusal:
        return JSONResponse({"error": str(refusal)}, status_code=409)
    if changed is None:
        return JSONResponse({"error": _NO_SUCH_MATCH}, status_code=404)
    changed["summary"]["can_choose"] = True
    return JSONResponse(changed)


@router.get("/utilities/lastfm/missing-albums")
async def utilities_lastfm_missing_albums(request: Request) -> JSONResponse:
    scope = await history_scope_for_request(request)
    query = request.query_params
    return JSONResponse(await run_in_threadpool(
        lastfm_matches.missing_albums_page, _app_config(request), scope.account_id, q=query.get("q", "")[:200],
        after=query.get("after", "")))


@router.get("/utilities/lastfm/no-count")
async def utilities_lastfm_no_count(request: Request) -> JSONResponse:
    """The library's songs without a public Last.fm count, a page of one section."""
    scope = await history_scope_for_request(request)
    query = request.query_params
    try:
        page = await run_in_threadpool(
            lastfm_matches.no_count_page, _app_config(request), scope.library_id, query.get("section", ""),
            q=query.get("q", "")[:200], after=query.get("after", ""))
    except ValueError:
        return JSONResponse({"error": "Unknown list."}, status_code=400)
    return JSONResponse(page)


@router.post("/utilities/integrations/lastfm/scrobbles/submit")
async def utilities_lastfm_scrobbles_submit(request: Request) -> JSONResponse:
    config = _app_config(request)
    logger = _app_logger(request)
    scope = await history_scope_for_request(request)
    _LASTFM_TOTAL_CACHE.pop(int(scope.account_id), None)
    retry_summary = {
        "pending_before": 0,
        "attempted": 0,
        "succeeded": 0,
        "failed": 0,
        "pending_after": 0,
    }
    try:
        counts = await run_in_threadpool(
            build_listen_history_status_counts,
            config,
            account_id=scope.account_id,
            library_id=scope.library_id,
        )
        pending_before = int(counts["pending_scrobble_count"])
        retry_summary["pending_before"] = pending_before
        retry_summary["pending_after"] = pending_before
    except Exception:
        error = "Album Haven could not submit pending scrobbles to Last.fm."
        await run_in_threadpool(
            _log_lastfm_pending_submit_failure, config, logger, scope, error, summary=retry_summary, failure_stage="pending_count_read",
        )
        return _json_response(({"ok": False, "error": error, **retry_summary}, 500))
    if not lastfm_api_enabled(config):
        error = "Last.fm API credentials are not configured on the server."
        await run_in_threadpool(
            _log_lastfm_pending_submit_failure, config, logger, scope, error, summary=retry_summary, failure_stage="api_configuration",
        )
        return _json_response(({"ok": False, "error": error, **retry_summary}, 503))
    try:
        session = await run_in_threadpool(
            get_saved_lastfm_session, config, account_id=scope.account_id,
        )
    except Exception:
        error = "Album Haven could not submit pending scrobbles to Last.fm."
        await run_in_threadpool(
            _log_lastfm_pending_submit_failure, config, logger, scope, error, summary=retry_summary, failure_stage="account_session_read",
        )
        return _json_response(({"ok": False, "error": error, **retry_summary}, 500))
    if session is None:
        error = "Last.fm account is not connected."
        await run_in_threadpool(
            _log_lastfm_pending_submit_failure, config, logger, scope, error, summary=retry_summary, failure_stage="account_connection",
        )
        return _json_response(({"ok": False, "error": error, **retry_summary}, 409))
    # The retry worker sends the scrobbles in batches; the page follows the pending count.
    submission = await run_in_threadpool(request_lastfm_submission, scope, config=config)
    return JSONResponse({
        "ok": True,
        "scrobbled": int(counts["listen_history_count"]),
        "pending": pending_before,
        **retry_summary,
        "queued": pending_before,
        "submission": {"state": submission, "error": ""},
    })


@router.get("/utilities/integrations/foobar/help")
def utilities_foobar_help() -> JSONResponse:
    return JSONResponse(build_foobar_help_payload(build_asset_url=build_foobar_asset_url))


@router.get("/utilities/integrations/foobar/assets/{asset_key}")
def utilities_foobar_asset(request: Request, asset_key: str) -> Response:
    try:
        asset_definition, asset_path = resolve_foobar_asset(asset_key)
    except KeyError:
        return JSONResponse({"ok": False, "error": "Unknown Foobar reference asset."}, status_code=404)
    media_type = str(asset_definition.get("mime_type") or "")
    if not media_type:
        media_type, _encoding = mimetypes.guess_type(asset_path.name)
    asset_download = str(request.query_params.get("download") or "").strip().lower() in {"1", "true", "yes"}
    return _file_response(
        request,
        asset_path,
        media_type=media_type or "text/plain",
        filename=str(asset_definition.get("filename") or asset_path.name),
        as_attachment=asset_download,
    )


@router.post(LOCAL_PLAYLIST_IMPORT_ANALYZE_ROUTE)
async def utilities_local_playlist_import_analyze(request: Request) -> JSONResponse:
    body, too_large = await _read_limited_body(
        request,
        max_bytes=MAX_LOCAL_PLAYLIST_ANALYZE_BYTES,
    )
    if too_large:
        return _json_response(
            (
                {
                    "ok": False,
                    "error": "Selected playlist file is too large for Phase 3 analysis. Limit: 2 MiB.",
                },
                413,
            )
        )
    parsed_file = _parse_multipart_file(
        body,
        str(request.headers.get("content-type") or ""),
        "playlist_file",
    )
    if parsed_file is None:
        return _json_response(({"ok": False, "error": "Select a local playlist file before running analysis."}, 400))

    filename, payload = parsed_file
    if len(payload) > MAX_LOCAL_PLAYLIST_ANALYZE_BYTES:
        return _json_response(
            (
                {
                    "ok": False,
                    "error": "Selected playlist file is too large for Phase 3 analysis. Limit: 2 MiB.",
                },
                413,
            )
        )
    try:
        return JSONResponse(analyze_local_playlist_upload(filename=filename, size_bytes=len(payload)))
    except ValueError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 400))


@router.post(LOCAL_PLAYLIST_IMPORT_EXECUTE_ROUTE)
async def utilities_local_playlist_import_execute() -> JSONResponse:
    return _json_response(
        (
            {
                "ok": False,
                "error": "Local playlist import execution lands in later phases after parser and persistence work.",
            },
            409,
        )
    )


@router.post("/utilities/integrations/lastfm")
async def utilities_lastfm_settings(request: Request) -> JSONResponse:
    history_scope = await history_scope_for_request(request)
    _LASTFM_TOTAL_CACHE.pop(int(history_scope.account_id), None)
    owner = {"account_id": history_scope.account_id, "library_id": history_scope.library_id}
    config = _app_config(request)
    logger = _app_logger(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())

    if payload.get("disconnect"):
        await run_in_threadpool(clear_lastfm_settings, config, account_id=history_scope.account_id)
        await run_in_threadpool(forget_love_changes, config, history_scope.account_id)
        return JSONResponse(
            {"ok": True, "integration": await run_in_threadpool(_enrich_lastfm_status, config, await run_in_threadpool(build_lastfm_status, config, account_id=history_scope.account_id), **owner)}
        )

    username = str(payload.get("username") or "").strip()
    password = str(payload.get("password") or "")
    timezone_name = str(payload.get("timezone") or "").strip()
    if payload.get("save_timezone_only") or "featured_artists" in payload:
        save, choice = ((save_lastfm_featured_place, payload["featured_artists"]) if "featured_artists" in payload
                        else (save_lastfm_user_timezone, timezone_name))
        try:
            integration = await run_in_threadpool(save, config, choice, account_id=history_scope.account_id)
        except LastfmError as exc:
            return _json_response(({"ok": False, "error": str(exc)}, 400))
        return JSONResponse({"ok": True, "integration": await run_in_threadpool(_enrich_lastfm_status, config, integration, **owner)})

    if not lastfm_api_enabled(config):
        return _json_response(
            ({"ok": False, "error": "Last.fm API credentials are not configured on the server."}, 503)
        )

    if not username or not password:
        return _json_response(({"ok": False, "error": "Last.fm username and password are required."}, 400))

    try:
        integration = await run_in_threadpool(
            authenticate_lastfm,
            config,
            username,
            password,
            connected_at=datetime.now(timezone.utc).isoformat(),
            user_timezone=timezone_name,
            account_id=history_scope.account_id,
        )
    except LastfmError as exc:
        try:
            await run_in_threadpool(
                log_app_event,
                config,
                logger,
                "Last.fm connection failed",
                level="warning",
                history=True,
                integration="Last.fm",
                status="failed",
                failure_stage="provider_authentication",
                error=_safe_lastfm_connection_error(exc),
                error_kind=exc.error_kind,
                error_code=exc.code,
                retryable=exc.retryable,
             history_scope=history_scope)
        except Exception as error:
            try:
                await log_caught_off_event_loop(
                    logger.exception,
                    "Failed to record the credential-safe Last.fm connection failure in log history.",
                    error=error,
                )
            except Exception:
                pass
        return _json_response(({"ok": False, "error": str(exc)}, 400))
    except Exception as exc:
        try:
            await run_in_threadpool(
                log_app_event,
                config,
                logger,
                "Last.fm connection failed",
                level="warning",
                history=True,
                integration="Last.fm",
                status="failed",
                failure_stage="provider_or_session_persistence",
                error="Album Haven could not complete the Last.fm connection.",
                error_kind=type(exc).__name__,
             history_scope=history_scope)
        except Exception as error:
            try:
                await log_caught_off_event_loop(
                    logger.exception,
                    "Failed to record the credential-safe Last.fm connection failure in log history.",
                    error=error,
                )
            except Exception:
                pass
        raise

    await run_in_threadpool(request_lastfm_reconnect_retry, history_scope.account_id, config=config)
    await run_in_threadpool(resume_after_connecting, config, history_scope.account_id)
    return JSONResponse({"ok": True, "integration": await run_in_threadpool(_enrich_lastfm_status, config, integration, **owner)})


@router.post("/playback/session/now-playing")
async def playback_session_now_playing(request: Request) -> JSONResponse:
    config = _app_config(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    await require_playback_claim(request, payload)
    payload = await resolve_listen_track(request, payload)
    trusted = await history_scope_for_request(request)
    session = await run_in_threadpool(get_saved_lastfm_session, config, account_id=trusted.account_id)
    if payload.get("measurement_version") is not None and session is None:
        return JSONResponse({"ok": False, "error": "account_scoped_scrobble_unavailable", "retryable": False}, status_code=409)
    captured = {"session": session}
    try:
        result = await run_in_threadpool(update_now_playing, config, normalize_playback_track_payload(payload), **captured)
    except LastfmError as exc:
        return _now_playing_failure_response(exc)
    return JSONResponse(_lastfm_submission_response(result, success_key="now_playing"))


# Last.fm error 8 asks the caller to try again; a repeated now-playing is harmless.
_NOW_PLAYING_RETRY_ERROR_CODES = frozenset({8})


def _now_playing_failure_response(exc: LastfmError) -> JSONResponse:
    """A transient Last.fm failure is a retryable 503, with `Retry-After` when rate limited; any other is a final 400."""
    transient = (exc.retryable or exc.code in _NOW_PLAYING_RETRY_ERROR_CODES) and exc.error_kind != "configuration_error"
    if not transient:
        return _json_response(({"ok": False, "error": str(exc)}, 400))
    headers = {"Retry-After": str(exc.retry_after_seconds)} if exc.retry_after_seconds is not None else None
    return JSONResponse({"ok": False, "error": str(exc), "retryable": True}, status_code=503, headers=headers)


@router.post("/playback/session/scrobble")
async def playback_session_scrobble(request: Request) -> JSONResponse:
    history_scope = await history_scope_for_request(request, required=False)
    config = _app_config(request)
    logger = _app_logger(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    if payload.get("measurement_version") is not None and payload.get("finalized") is True:
        # Finalizing a measured listen is the /playback/session/complete write.
        await require_action("integration.lastfm.complete")(request)
    await require_playback_claim(request, payload)
    payload = await resolve_listen_track(request, payload)
    trusted = await history_scope_for_request(request)
    session = await run_in_threadpool(get_saved_lastfm_session, config, account_id=trusted.account_id)
    if payload.get("measurement_version") is not None and session is None:
        return JSONResponse({"ok": False, "error": "account_scoped_scrobble_unavailable", "retryable": False}, status_code=409)
    captured = {"session": session}
    if payload.get("measurement_version") is not None:
        try:
            result, status = await run_in_threadpool(record_playback_session_complete, config,
                {**payload, "finalized": payload.get("finalized", False)}, account_id=trusted.account_id, library_id=trusted.library_id,
                lastfm_session=session, user_timezone="UTC",
                normalize_playback_track_payload=normalize_playback_track_payload,
                is_meaningful_listen_session=is_meaningful_listen_session,
                append_listen_history_entry=append_listen_history_entry,
                update_listen_history_entry=update_listen_history_entry,
                scrobble_track=scrobble_track, log_lastfm_scrobble_event=lambda *args, **kwargs: None)
            return JSONResponse(result, status_code=status)
        except ValueError as error:
            return JSONResponse({"ok": False, "error": "Invalid or conflicting listen snapshot"}, status_code=getattr(error, "status_code", 400))
    # An older tab's unmeasured scrobble is held to the same Last.fm threshold as a measured listen.
    if not has_heard_scrobble_threshold(payload):
        return JSONResponse({"ok": True, "scrobbled": False, "ignored": True})
    try:
        result = await run_in_threadpool(scrobble_track, config, normalize_playback_track_payload(payload), **captured)
    except LastfmError as exc:
        await run_in_threadpool(
            _log_lastfm_scrobble_event,
            config,
            logger,
            "Last.fm scrobble failed",
            level="warning",
            payload=payload,
            error=str(exc),
         history_scope=history_scope)
        return _json_response(({"ok": False, "error": str(exc)}, 400))
    response_payload = _lastfm_submission_response(result, success_key="scrobbled")
    await run_in_threadpool(
        _log_lastfm_scrobble_event,
        config,
        logger,
        "Last.fm scrobble succeeded" if response_payload.get("scrobbled", True) else "Last.fm scrobble not submitted",
        level="info" if response_payload.get("scrobbled", True) else "warning",
        payload=payload,
        error="" if response_payload.get("scrobbled", True) else str(response_payload.get("message", "")),
     history_scope=history_scope)
    return JSONResponse(response_payload)


@router.post("/playback/session/complete")
async def playback_session_complete(request: Request) -> JSONResponse:
    history_scope = await history_scope_for_request(request, required=False)
    config = _app_config(request)
    logger = _app_logger(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    replay = payload.get("replay") is True
    try:
        payload = await require_listen_write_authority(request, payload)
    except ListenOwnerMismatch:
        return JSONResponse({"ok": False, "error": "listen_owner_mismatch"}, status_code=403)
    payload = await resolve_listen_track(request, payload, replay=replay)
    if payload.get("measurement_version") != "rendered-pcm-v1":
        return JSONResponse({"ok": False, "error": "unsupported_measurement"}, status_code=400)
    scope = {}
    if payload.get("measurement_version") is not None:
        trusted = await history_scope_for_request(request)
        scope = {"account_id": trusted.account_id, "library_id": trusted.library_id}
        scope["lastfm_session"] = await run_in_threadpool(get_saved_lastfm_session, config, account_id=trusted.account_id)
    try:
        response_payload, status_code = await run_in_threadpool(
            record_playback_session_complete,
            config,
            payload,
            user_timezone="UTC" if scope else await run_in_threadpool(get_lastfm_user_timezone, config),
            **scope,
            normalize_playback_track_payload=normalize_playback_track_payload,
            is_meaningful_listen_session=is_meaningful_listen_session,
            append_listen_history_entry=append_listen_history_entry,
            update_listen_history_entry=update_listen_history_entry,
            scrobble_track=scrobble_track,
            log_lastfm_scrobble_event=lambda action, **kwargs: _log_lastfm_scrobble_event(
                config,
                logger,
                action,
                **kwargs,
             history_scope=history_scope),
        )
    except ValueError as error:
        return JSONResponse({"ok": False, "error": "Invalid or conflicting listen completion"}, status_code=getattr(error, "status_code", 400))
    return JSONResponse(response_payload, status_code=status_code)


@router.post("/loops/create")
async def create_saved_loop(request: Request) -> JSONResponse:
    history_scope = await history_scope_for_request(request, required=False)
    config = _app_config(request)
    scope = await saved_loop_scope(request)
    library_state = _library_state(request)
    logger = _app_logger(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())

    return await run_in_threadpool(_create_saved_loop_response, config, scope, library_state, logger, payload, history_scope)


def _library_file_entry(config: dict[str, object], library_state: dict[str, object], path: str) -> JsonDict | None:
    """One track's library entry, read by key; the runtime mirror only without the library database."""
    from music_app.services.library_browse_postgres import (
        PostgresLibraryBrowseRepository,
        is_library_browse_postgres_available,
    )

    if is_library_browse_postgres_available(config):
        return PostgresLibraryBrowseRepository(config).build_track_file_entries_by_paths({path}).get(path)
    return (library_state.get("file_cache") or {}).get(path)


def _create_saved_loop_response(config: dict[str, object], scope: dict[str, object], library_state: dict[str, object], logger: logging.Logger, payload: JsonDict, history_scope: HistoryScope | None) -> JSONResponse:
    validated, error_response = validate_loop_create_payload(payload)
    if error_response is not None:
        return _json_response(error_response)

    source_details, source_error = resolve_loop_creation_source(
        payload,
        config=config,
        get_loop=lambda config, key: get_loop(config,key,**scope),
        resolve_loop_media_path=lambda config,key: resolve_loop_media_path(config,key,**scope),
        normalize_music_file_path=lambda raw_path: resolve_configured_media_path(config, raw_path),
        file_entry=lambda path: _library_file_entry(config, library_state, path),
        scope=scope,
    )
    if source_error is not None:
        return _json_response(source_error)

    source_path = source_details["source_path"]
    if not source_path.exists() or not source_path.is_file():
        return _json_response(({"ok": False, "error": "Source file does not exist"}, 400))

    if not source_details['parent_loop_id']:
        try:
            precise_duration = float(probe_loop_source_duration(source_path))
            if not math.isfinite(precise_duration) or precise_duration <= 0 or validated['end_seconds'] > precise_duration + .001:
                raise ValueError('Invalid source duration')
            validated['end_seconds'] = min(validated['end_seconds'],precise_duration)
            if validated['end_seconds'] <= validated['start_seconds']:
                raise ValueError('Invalid source range')
            source_details['original_end_seconds'] = validated['end_seconds']
        except (TypeError,ValueError,RuntimeError,OverflowError):
            return _json_response(({'ok':False,'error':'Loop range exceeds the precise source duration or duration is unavailable'},400))

    loop_id = uuid.uuid4().hex
    try:
        output_path = create_loop_file(
            config,
            source_path,
            float(validated["start_seconds"]),
            float(validated["end_seconds"]),
            loop_id,
            **scope,
        )
    except Exception:
        logging.getLogger(__name__).exception('Saved-loop media generation failed')
        return _json_response(({"ok": False, "error": "Unable to generate saved-loop audio. Please try again."}, 500))

    item = build_loop_item(
        loop_id=loop_id,
        name=str(validated["name"]),
        path=output_path,
        source_path=source_path,
        start_seconds=float(validated["start_seconds"]),
        end_seconds=float(validated["end_seconds"]),
        artist=str(source_details["artist"]),
        title=str(source_details["title"]),
        album=str(source_details["album"]),
        cover_path=str(source_details["cover_path"]),
        parent_loop_id=str(source_details["parent_loop_id"]),
        original_start_seconds=source_details["original_start_seconds"],
        original_end_seconds=source_details["original_end_seconds"],
    )
    try:
        item = add_loop(config, item, **scope) or item
    except LoopOrderError as error:
        output_path.unlink(missing_ok=True)
        return _json_response((project_loop_order_for_client(error.payload),error.status_code))
    except Exception:
        output_path.unlink(missing_ok=True)
        raise
    log_app_event(
        config,
        logger,
        "Loop created",
        level="info",
        history=True,
        loop_id=loop_id,
        name=str(validated["name"]),
        artist=str(source_details["artist"]),
        album=str(source_details["album"]),
        source_path=str(source_path),
     history_scope=history_scope)
    return JSONResponse({"ok": True, "loop": project_loop_for_client(item), "loops": [project_loop_for_client(row) for row in load_loops(config, **scope)]})


@router.post("/loops/pitch-preview")
async def create_loop_pitch_preview(request: Request) -> JSONResponse:
    config = _app_config(request)
    scope = await saved_loop_scope(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    return await run_in_threadpool(_create_loop_pitch_preview_response, config, scope, payload)


def _create_loop_pitch_preview_response(config: dict[str, object], scope: dict[str, object], payload: JsonDict) -> JSONResponse:
    loop_id, loop_error = parse_required_loop_id(payload)
    if loop_error is not None:
        return _json_response(loop_error)
    semitones, pitch_error = parse_pitch_semitones(payload)
    if pitch_error is not None:
        return _json_response(pitch_error)
    source_path = resolve_loop_media_path(config, loop_id, **scope)
    if source_path is None:
        return _json_response(({"ok": False, "error": "Saved loop source file was not found"}, 404))
    if semitones == 0:
        return JSONResponse({"ok": True, "preview_id": "", "media_url": f"/loops/media/{loop_id}", "semitones": 0})
    try:
        preview_id, _path = create_pitch_preview_file(config, loop_id, source_path, semitones, **scope)
    except Exception:
        logging.getLogger(__name__).exception('Saved-loop media generation failed')
        return _json_response(({"ok": False, "error": "Unable to generate saved-loop audio. Please try again."}, 500))
    if get_loop(config,loop_id,**scope) is None:
        _path.unlink(missing_ok=True)
        return _json_response(({'ok':False,'error':'Saved loop was removed'},404))
    return JSONResponse(
        {
            "ok": True,
            "preview_id": preview_id,
            "media_url": f"/loops/pitch-preview/{preview_id}",
            "semitones": semitones,
        }
    )


@router.post("/loops/delete")
async def delete_saved_loop(request: Request) -> JSONResponse:
    config = _app_config(request)
    scope = await saved_loop_scope(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    return await run_in_threadpool(_delete_saved_loop_response, config, scope, payload)


def _delete_saved_loop_response(config: dict[str, object], scope: dict[str, object], payload: JsonDict) -> JSONResponse:
    loop_id, error_response = parse_required_loop_id(payload)
    if error_response is not None:
        return _json_response(error_response)
    deleted, loops = delete_loop(config, loop_id, **scope)
    if not deleted:
        return _json_response(({"ok": False, "error": "Loop was not found"}, 404))
    return JSONResponse({"ok": True, "loops": [project_loop_for_client(row) for row in loops]})


@router.post("/loops/reorder")
async def reorder_saved_loops(request: Request) -> JSONResponse:
    config = _app_config(request)
    scope = await saved_loop_scope(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    return await run_in_threadpool(_reorder_saved_loops_response, config, scope, payload)


def _reorder_saved_loops_response(config: dict[str, object], scope: dict[str, object], payload: JsonDict) -> JSONResponse:
    ordered_ids = payload.get("ordered_ids")
    if not isinstance(ordered_ids, list):
        return _json_response(({"ok": False, "error": "ordered_ids must be a list"}, 400))
    try:
        snapshot = reorder_loops(config, ordered_ids, song_key=payload.get('song_key'), expected_revision=payload.get('expected_revision'), **scope)
    except LoopOrderError as error:
        return _json_response((project_loop_order_for_client(error.payload),error.status_code))
    return JSONResponse({'ok':True, **project_loop_order_for_client(snapshot)})


async def _reserved_playlist_response(request: Request, *, create_route: bool = False) -> JSONResponse:
    if create_route:
        body, too_large = await _read_limited_body(
            request,
            max_bytes=MAX_LOCAL_PLAYLIST_ANALYZE_BYTES,
        )
        if too_large:
            return _json_response(({"ok": False, "error": _PLAYLIST_MUTATION_ERROR}, 409))
        parsed_file = _parse_multipart_file(
            body,
            str(request.headers.get("content-type") or ""),
            "playlist_file",
        )
        if parsed_file is not None and is_supported_local_playlist_filename(parsed_file[0]):
            return _json_response((_playlist_upload_redirect_payload(), 409))
    return _json_response(({"ok": False, "error": _PLAYLIST_MUTATION_ERROR}, 409))


@router.post("/playlists")
async def playlists_create_reserved(request: Request) -> JSONResponse:
    return await _reserved_playlist_response(request, create_route=True)


@router.post("/playlists/derived-popular-tracks")
async def playlist_derived_create_reserved(request: Request) -> JSONResponse:
    return await _reserved_playlist_response(request)


@router.patch("/playlists/{playlist_ref}")
@router.delete("/playlists/{playlist_ref}")
async def playlists_mutate_reserved(request: Request, playlist_ref: str) -> JSONResponse:
    return await _reserved_playlist_response(request)


@router.post("/playlists/{playlist_ref}/items")
async def playlist_items_create_reserved(request: Request, playlist_ref: str) -> JSONResponse:
    return await _reserved_playlist_response(request)


@router.patch("/playlists/{playlist_ref}/items/{playlist_item_ref}")
@router.delete("/playlists/{playlist_ref}/items/{playlist_item_ref}")
async def playlist_items_mutate_reserved(request: Request, playlist_ref: str, playlist_item_ref: str) -> JSONResponse:
    return await _reserved_playlist_response(request)


@router.post("/playlists/{playlist_ref}/items/reorder")
async def playlist_items_reorder_reserved(request: Request, playlist_ref: str) -> JSONResponse:
    return await _reserved_playlist_response(request)


@router.put("/playlists/{playlist_ref}/cover")
@router.delete("/playlists/{playlist_ref}/cover")
async def playlist_cover_mutate_reserved(request: Request, playlist_ref: str) -> JSONResponse:
    return await _reserved_playlist_response(request)


@router.post("/playlists/{playlist_ref}/access-grants")
async def playlist_access_grants_create_reserved(request: Request, playlist_ref: str) -> JSONResponse:
    return await _reserved_playlist_response(request)


@router.patch("/playlists/{playlist_ref}/access-grants/{grant_ref}")
@router.delete("/playlists/{playlist_ref}/access-grants/{grant_ref}")
async def playlist_access_grants_mutate_reserved(request: Request, playlist_ref: str, grant_ref: str) -> JSONResponse:
    return await _reserved_playlist_response(request)


@router.post("/playlists/{playlist_ref}/regenerate-derived-items")
async def playlist_derived_regenerate_reserved(request: Request, playlist_ref: str) -> JSONResponse:
    return await _reserved_playlist_response(request)


@router.post("/playlists/{playlist_ref}/default-sort")
async def playlist_default_sort_reserved(request: Request, playlist_ref: str) -> JSONResponse:
    return await _reserved_playlist_response(request)


@router.post("/playlists/{playlist_ref}/playback-settings")
async def playlist_playback_settings_reserved(request: Request, playlist_ref: str) -> JSONResponse:
    return await _reserved_playlist_response(request)


@router.post("/album-ratings")
async def album_rating_write(request: Request) -> JSONResponse:
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    return await run_in_threadpool(_album_rating_write_response, request, payload)


def _album_rating_write_response(request: Request, payload: JsonDict) -> JSONResponse:
    album_key = payload.get("album_key")
    if not isinstance(album_key, str) or not album_key.strip():
        return _json_response(({"ok": False, "error": "Album rating payload must include an album_key."}, 400))
    rating = payload.get("rating")
    if "rating" not in payload or (rating is not None and (type(rating) is not int or not 1 <= rating <= 10)):
        return _json_response(({"ok": False, "error": "Album rating must be null or an integer between 1 and 10."}, 400))
    actor = request.state.current_actor
    saved = PostgresAlbumRatingsService(_app_config(request)).save_album_rating(
        album_key, rating, account_id=actor.account_id, library_id=actor.current_library_id,
    )
    if not saved:
        return _json_response(({"ok": False, "error": "This album is no longer in the library."}, 404))
    return JSONResponse({"ok": True, "album_key": album_key.strip(), "rating": rating})


@router.get("/lastfm-listens")
def lastfm_listens_read(request: Request) -> JSONResponse:
    """Everyone's Last.fm listens of the album cards and artist headers on screen."""
    try:
        album_ids = [int(value) for value in request.query_params.getlist("album")]
    except ValueError:
        return _json_response(({"ok": False, "error": "An album is named by its number."}, 400))
    artists = [name for name in request.query_params.getlist("artist") if name.strip()]
    if len(album_ids) + len(artists) > MOST_KEYS or any(not 0 < number < 2 ** 63 for number in album_ids):
        return _json_response(({"ok": False, "error": f"Ask for at most {MOST_KEYS} albums and artists."}, 400))
    actor = request.state.current_actor
    return JSONResponse({"ok": True, **read_gallery_listens(
        _app_config(request), actor.current_library_id, album_ids, artists)})


@router.post("/lastfm-listens/visit")
async def lastfm_visit_write(request: Request) -> JSONResponse:
    """Someone opened this artist or album: its Last.fm numbers are brought up to date in the background, and for an album
    their own plays and loves too. Opening the app itself (`app`) reads only those."""
    payload = await _json_payload(request)
    artist, album_id = (payload or {}).get("artist") or "", (payload or {}).get("album_id") or 0
    opened = (payload or {}).get("app") is True
    if not isinstance(artist, str) or type(album_id) is not int or not 0 <= album_id < 2 ** 63 \
            or bool(artist.strip()) + bool(album_id) + opened != 1:
        return _json_response(({"ok": False, "error": "A visit names an artist or an album."}, 400))
    asked = 0 if opened else await run_in_threadpool(
        note_visit, _app_config(request), request.state.current_actor.current_library_id,
        artist=artist, album_id=album_id)
    if album_id or opened:
        await run_in_threadpool(refresh_for_visit, _app_config(request), request.state.current_actor.account_id)
    return JSONResponse({"ok": True, "asked": asked}, status_code=202)


@router.get("/track-preferences")
def track_preference_read(request: Request) -> JSONResponse:
    """The signed-in person's stars and love for one song: the player asks for a song no table listed."""
    try:
        track_ref = _resolve_track_preference_ref(request, dict(request.query_params))
    except PlaybackContractError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, exc.status_code))
    if not track_ref:
        return _json_response(({"ok": False, "error": "Name the song by track_ref or media_ref."}, 400))
    actor = request.state.current_actor
    preferences = build_track_preference_overlay_lookup(
        _app_config(request), actor_id=str(actor.account_id), account_id=actor.account_id,
        library_id=actor.current_library_id, track_refs=[track_ref],
    )
    return JSONResponse({
        "ok": True,
        "track_preference": next(iter(preferences.values()), None) or default_track_preference_overlay(),
    })


@router.post("/track-preferences")
async def track_preferences_write(request: Request) -> JSONResponse:
    config = _app_config(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())

    return await run_in_threadpool(_track_preferences_write_response, request, config, payload)


def _track_preferences_write_response(request: Request, config: dict[str, object], payload: JsonDict) -> JSONResponse:
    try:
        track_ref = _resolve_track_preference_ref(request, payload)
    except PlaybackContractError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, exc.status_code))
    if not track_ref:
        return _json_response(({"ok": False, "error": "Track preference payload must include a track_ref or media_ref."}, 400))

    track_preference_payload = payload.get("track_preference")
    if not isinstance(track_preference_payload, dict):
        return _json_response(
            ({"ok": False, "error": "Track preference payload must include a track_preference object."}, 400)
        )

    try:
        result = save_track_preference(
            config,
            track_ref,
            track_preference_payload,
            actor_id=str(request.state.current_actor.account_id),
            account_id=request.state.current_actor.account_id,
            library_id=request.state.current_actor.current_library_id,
            client_surface_class=_client_surface_class_from_asgi(request),
        )
    except ValueError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 400))

    response_result = dict(result)
    media_ref = str(payload.get("media_ref") or "").strip()
    if media_ref:
        response_result.pop("track_ref", None)
        response_result["media_ref"] = media_ref
    return JSONResponse({"ok": True, **response_result})
