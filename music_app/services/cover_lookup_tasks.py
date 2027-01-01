from __future__ import annotations

from concurrent.futures import Future
from collections.abc import Mapping
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from threading import Condition, Event, Lock
from time import monotonic
import uuid
from weakref import WeakSet

from music_app.services.cover_provider_candidates import (
    CURRENT_USE_LOOKUP_MATCH_FIELDS,
    normalize_remote_image_url,
)
from music_app.services.cover_lookup_notifications import (
    admit_cover_lookup_notification,
    count_cover_lookup_notifications,
    delete_cover_lookup_notifications,
    interrupt_stale_cover_lookup_notifications,
    load_cover_lookup_notification_summaries,
    load_cover_lookup_notification_summary_page,
    load_cover_lookup_notifications,
    load_cover_lookup_notification,
    load_reusable_cover_lookup_notification,
    save_cover_lookup_notifications,
    upsert_guarded_cover_lookup_notifications,
    upsert_cover_lookup_notifications,
)
from music_app.services.cover_lookup_jobs import build_cover_lookup_job_contract
from music_app.services.musicbrainz_correction_display import corrected_names, with_corrected_names


_COVER_LOOKUP_TASKS: dict[str, dict[str, object]] = {}
_COVER_LOOKUP_TASKS_LOCK = Lock()
_COVER_LOOKUP_WORKERS_CHANGED = Condition(_COVER_LOOKUP_TASKS_LOCK)
_COVER_LOOKUP_CANCEL_EVENTS: dict[str, Event] = {}
# The runs (by their cancel event) whose worker has claimed its completion: a cancel then answers that the
# search had already finished. A new run of a reused task has a new event, so a claim never outlives its run.
_COVER_LOOKUP_COMPLETION_CLAIMS: WeakSet[Event] = WeakSet()
_COVER_LOOKUP_FUTURES: dict[str, set[Future]] = {}
_COVER_LOOKUP_TASK_REVISIONS: dict[str, int] = {}
_COVER_LOOKUP_PERSISTENCE_LOCKS: dict[str, Lock] = {}
_TERMINAL_COVER_LOOKUP_STATUSES = {"completed", "failed", "canceled"}
STALE_COVER_LOOKUP_TIMEOUT = timedelta(minutes=15)
_STALE_COVER_LOOKUP_RECONCILIATION_SECONDS = 30.0
_STALE_COVER_LOOKUP_RECONCILIATION_LOCK = Lock()
_NEXT_STALE_COVER_LOOKUP_RECONCILIATION = 0.0
MAX_ACTIVE_COVER_LOOKUP_MATCHES = 64
ACTIVE_COVER_LOOKUP_MATCH_FIELDS = frozenset(CURRENT_USE_LOOKUP_MATCH_FIELDS - {"debug"})
MAX_ACTIVE_COVER_LOOKUP_STRING_CHARS = 2_048
MAX_ACTIVE_COVER_LOOKUP_MATCHES_JSON_BYTES = 256 * 1_024

_COVER_LOOKUP_LIST_ALBUM_FIELDS = (
    "album_id",
    "key",
    "name",
    "album",
    "album_artist",
    "artist",
    "year",
    "display_title",
    "display_artist",
    "display_year",
    "artist_corrected",
    "cover_path",
    "cover_preview_url",
    "cover_revision",
    "remote_cover_url",
    "remote_cover_thumbnail_url",
    "remote_cover_source",
    "remote_cover_source_label",
    "remote_cover_album_url",
    "remote_cover_width",
    "remote_cover_height",
)
_COVER_LOOKUP_LIST_TASK_FIELDS = (
    "id",
    "status",
    "type",
    "artist",
    "album",
    "year",
    "progress",
    "progress_label",
    "message",
    "result_kind",
    "notification_action_taken",
    "notification_completed_at",
    "notification_order_at",
    "notification_expires_at",
    "created_at",
    "started_at",
    "updated_at",
    "finished_at",
    "cancel_requested",
    "caa_empty_notice",
    "selected_candidate_id",
        "search_generation",
    "save_generation",
    "best_candidate_id",
    "candidate_revision",
    "candidate_updated_at",
)


def cover_lookup_result(task_id: str) -> dict[str, object]:
    with _COVER_LOOKUP_TASKS_LOCK:
        payload = _COVER_LOOKUP_TASKS.get(task_id, {})
        return {key: value for key, value in payload.items() if key != "cancel_event"}


def cover_lookup_task_id_for_generation(search_generation: str) -> str:
    """The live task now running or holding ``search_generation`` (a reused task changes generation per run)."""
    generation = str(search_generation or "").strip()
    if not generation:
        return ""
    with _COVER_LOOKUP_TASKS_LOCK:
        return next((
            str(task_id) for task_id, payload in _COVER_LOOKUP_TASKS.items()
            if str(payload.get("search_generation") or "").strip() == generation
        ), "")


def _sanitize_cover_lookup_value(value: object) -> object:
    if isinstance(value, dict):
        sanitized: dict[str, object] = {}
        for key, item in value.items():
            normalized_key = str(key or "")
            if normalized_key in {"prefetched_raw_bytes", "raw_bytes"}:
                continue
            if isinstance(item, bytes):
                continue
            sanitized[normalized_key] = _sanitize_cover_lookup_value(item)
        return sanitized
    if isinstance(value, list):
        return [_sanitize_cover_lookup_value(item) for item in value]
    if isinstance(value, tuple):
        return [_sanitize_cover_lookup_value(item) for item in value]
    if isinstance(value, bytes):
        return None
    return value


def _bounded_active_cover_lookup_matches(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    matches: list[dict[str, object]] = []
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    for item in value:
        sanitized = _sanitize_cover_lookup_value(item)
        if not isinstance(sanitized, dict):
            continue
        bounded: dict[str, object] = {}
        for key, item_value in sanitized.items():
            if key not in ACTIVE_COVER_LOOKUP_MATCH_FIELDS:
                continue
            if isinstance(item_value, str):
                bounded[key] = item_value[:MAX_ACTIVE_COVER_LOOKUP_STRING_CHARS]
            elif item_value is None or isinstance(item_value, bool | int | float):
                bounded[key] = item_value
        candidate_id = str(bounded.get("id") or "").strip()
        normalized_url = normalize_remote_image_url(str(bounded.get("url") or ""))
        candidate_id_key = candidate_id.casefold()
        normalized_url_key = normalized_url.casefold()
        if not candidate_id_key and not normalized_url_key:
            continue
        if candidate_id_key and candidate_id_key in seen_ids:
            continue
        if normalized_url_key and normalized_url_key in seen_urls:
            continue
        if candidate_id:
            bounded["id"] = candidate_id
        if normalized_url:
            bounded["url"] = normalized_url
        candidate_matches = [*matches, bounded]
        if len(json.dumps(candidate_matches).encode("utf-8")) > MAX_ACTIVE_COVER_LOOKUP_MATCHES_JSON_BYTES:
            break
        if candidate_id:
            seen_ids.add(candidate_id_key)
        if normalized_url:
            seen_urls.add(normalized_url_key)
        matches.append(bounded)
        if len(matches) >= MAX_ACTIVE_COVER_LOOKUP_MATCHES:
            break
    return matches


def serialize_cover_lookup_task_payload(
    task_payload: dict[str, object] | None, *, include_retained_candidates: bool = False,
) -> dict[str, object] | None:
    if not isinstance(task_payload, dict):
        return None
    sanitized = _sanitize_cover_lookup_value(task_payload)
    if isinstance(sanitized, dict) and not is_terminal_cover_lookup_task(sanitized):
        if "possible_matches" in sanitized:
            matches = sanitized.get("possible_matches")
            retained_count = sanitized.get("retained_candidate_count", 0)
            if include_retained_candidates and isinstance(matches, list) and isinstance(retained_count, int):
                # The server-owned prefix is known inventory; bound only newly arriving candidates.
                retained_count = min(max(0, retained_count), len(matches))
                sanitized["possible_matches"] = [
                    *matches[:retained_count],
                    *_bounded_active_cover_lookup_matches(matches[retained_count:]),
                ]
            else:
                sanitized["possible_matches"] = _bounded_active_cover_lookup_matches(matches)
    return sanitized if isinstance(sanitized, dict) else None


def is_terminal_cover_lookup_task(task_payload: dict[str, object] | None) -> bool:
    status = str((task_payload or {}).get("status") or "").strip().casefold()
    return status in _TERMINAL_COVER_LOOKUP_STATUSES


def _is_actioned_cover_lookup_notification(task_payload: Mapping[str, object] | None) -> bool:
    return is_terminal_cover_lookup_task(dict(task_payload or {})) and bool(
        (task_payload or {}).get("notification_action_taken")
    )


def _interrupt_stale_cover_lookup_task(
    task_payload: dict[str, object],
    *,
    now: datetime,
) -> dict[str, object]:
    status = str(task_payload.get("status") or "").strip().casefold()
    if status not in {"pending", "running"}:
        return task_payload
    activity_times = []
    for field in ("candidate_updated_at", "updated_at", "started_at", "created_at"):
        raw_timestamp = str(task_payload.get(field) or "").strip()
        if not raw_timestamp:
            continue
        try:
            activity_time = datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
        except ValueError:
            continue
        if activity_time.tzinfo is None:
            activity_time = activity_time.replace(tzinfo=timezone.utc)
        activity_times.append(activity_time.astimezone(timezone.utc))
    if not activity_times:
        return task_payload
    if now - max(activity_times) < STALE_COVER_LOOKUP_TIMEOUT:
        return task_payload
    interrupted_at = now.isoformat()
    return {
        **task_payload,
        "status": "failed",
        "result_kind": "interrupted",
        "progress_label": "Interrupted",
        "message": "Cover lookup stopped before it could finish. Retry when ready.",
        "finished_at": interrupted_at,
        "updated_at": interrupted_at,
        "notification_action_taken": False,
        "notification_completed_at": interrupted_at,
    }


def summarize_cover_lookup_task_for_list(
    task_payload: dict[str, object] | None,
) -> dict[str, object]:
    serialized = serialize_cover_lookup_task_payload(task_payload) or {}
    if not serialized:
        return {}
    summary = {
        field: serialized[field]
        for field in _COVER_LOOKUP_LIST_TASK_FIELDS
        if field in serialized
    }
    job_contract = serialized.get("job_contract")
    if isinstance(job_contract, Mapping):
        job_kind = str(job_contract.get("job_kind") or "").strip()
        if job_kind:
            summary["job_kind"] = job_kind
    matches = serialized.get("possible_matches")
    if is_terminal_cover_lookup_task(serialized):
        if not isinstance(matches, list) and "possible_match_count" in serialized:
            summary["possible_match_count"] = max(
                0, int(serialized.get("possible_match_count") or 0)
            )
        else:
            summary["possible_match_count"] = sum(
                1
                for match in (matches or [])
                if isinstance(match, Mapping)
                and str(match.get("art_kind") or "cover") in {"cover", "other"}
            )
    elif isinstance(matches, list):
        summary["possible_matches"] = matches
    album_payload = serialized.get("album_payload")
    if isinstance(album_payload, Mapping):
        compact_album = {
            field: album_payload[field]
            for field in _COVER_LOOKUP_LIST_ALBUM_FIELDS
            if field in album_payload
        }
        summary["album_payload"] = compact_album
    return summary


def normalize_cover_lookup_notification_task(task_payload: dict[str, object] | None) -> dict[str, object] | None:
    serialized = serialize_cover_lookup_task_payload(task_payload)
    if not isinstance(serialized, dict):
        return None
    task_id = str(serialized.get("id") or "").strip()
    if not task_id or not is_terminal_cover_lookup_task(serialized):
        return None
    completed_at = (
        str(serialized.get("notification_completed_at") or "").strip()
        or str(serialized.get("finished_at") or "").strip()
        or str(serialized.get("updated_at") or "").strip()
        or str(serialized.get("created_at") or "").strip()
        or datetime.now(timezone.utc).isoformat()
    )
    serialized["id"] = task_id
    serialized["notification_action_taken"] = bool(serialized.get("notification_action_taken"))
    serialized["notification_completed_at"] = completed_at
    serialized["notification_expires_at"] = ""
    return serialized


def _normalize_cover_lookup_persisted_task(
    task_payload: dict[str, object] | None,
) -> dict[str, object] | None:
    normalized_notification = normalize_cover_lookup_notification_task(task_payload)
    if normalized_notification is not None:
        return normalized_notification
    serialized = serialize_cover_lookup_task_payload(task_payload, include_retained_candidates=True)
    if not isinstance(serialized, dict):
        return None
    task_id = str(serialized.get("id") or "").strip()
    status = str(serialized.get("status") or "").strip().casefold()
    if not task_id or status not in {"pending", "running"}:
        return None
    serialized["id"] = task_id
    serialized["notification_action_taken"] = False
    serialized["notification_completed_at"] = ""
    serialized["notification_expires_at"] = ""
    return serialized


def _sort_cover_lookup_task_key(task_payload: dict[str, object]) -> tuple[str, str]:
    timestamp = (
        str(task_payload.get("notification_order_at") or "").strip()
        or str(task_payload.get("notification_completed_at") or "").strip()
        or str(task_payload.get("finished_at") or "").strip()
        or str(task_payload.get("updated_at") or "").strip()
        or str(task_payload.get("created_at") or "").strip()
    )
    return (timestamp, str(task_payload.get("id") or ""))


def _hold_cover_lookup_persistence_locks(stack: ExitStack, task_ids: set[str]) -> None:
    """Hold each task's persistence lock, always taken in sorted order."""
    with _COVER_LOOKUP_TASKS_LOCK:
        persistence_locks = [
            _COVER_LOOKUP_PERSISTENCE_LOCKS.setdefault(task_id, Lock())
            for task_id in sorted(task_ids)
        ]
    for persistence_lock in persistence_locks:
        stack.enter_context(persistence_lock)


def _save_cover_lookup_notification_tasks(
    snapshots: list[tuple[dict[str, object], int]],
    *,
    config: Mapping[str, object] | None = None,
    guard_search_generation: bool = False,
) -> None:
    """Persist task snapshots still at their revision, in one store write."""
    if config is None:
        return
    pending: dict[str, tuple[dict[str, object], int]] = {}
    for task_payload, expected_revision in snapshots:
        if bool(task_payload.get("internal")):
            continue
        normalized = _normalize_cover_lookup_persisted_task(task_payload)
        if normalized is not None:
            pending[str(normalized.get("id") or "")] = (normalized, expected_revision)
    if not pending:
        return

    def current_tasks() -> list[tuple[dict[str, object], int]]:
        with _COVER_LOOKUP_TASKS_LOCK:
            return [
                (task, revision)
                for task_id, (task, revision) in sorted(pending.items())
                if _COVER_LOOKUP_TASK_REVISIONS.get(task_id, 0) == revision
            ]

    if str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip():
        with ExitStack() as stack:
            _hold_cover_lookup_persistence_locks(stack, set(pending))
            current = current_tasks()
            unguarded = current
            if guard_search_generation:
                # A task carrying its search generation is written only while that
                # search still owns its stored notification.
                unguarded = []
                guarded = []
                for task, revision in current:
                    generation = str(task.get("search_generation") or "")
                    if generation:
                        guarded.append((task, revision, generation))
                    else:
                        unguarded.append((task, revision))
                upsert_guarded_cover_lookup_notifications(config, guarded)
            if unguarded:
                upsert_cover_lookup_notifications(config, unguarded)
        return
    persisted = load_cover_lookup_notifications(config)
    current_by_id = {str(task.get("id") or ""): task for task, _revision in current_tasks()}
    if not current_by_id:
        return
    next_tasks = [item for item in persisted if str(item.get("id") or "") not in current_by_id]
    next_tasks.extend(current_by_id.values())
    next_tasks.sort(key=_sort_cover_lookup_task_key, reverse=True)
    save_cover_lookup_notifications(config, next_tasks)


def _remove_cover_lookup_notification_tasks(
    task_ids: set[str],
    *,
    config: Mapping[str, object] | None = None,
) -> set[str]:
    if not task_ids or config is None:
        return set()
    if str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip():
        with ExitStack() as stack:
            _hold_cover_lookup_persistence_locks(stack, task_ids)
            return delete_cover_lookup_notifications(config, task_ids)
    persisted = load_cover_lookup_notifications(config)
    removed_ids = {
        str(item.get("id") or "").strip()
        for item in persisted
        if str(item.get("id") or "").strip() in task_ids
    }
    if removed_ids:
        next_tasks = [item for item in persisted if str(item.get("id") or "").strip() not in removed_ids]
        save_cover_lookup_notifications(config, next_tasks)
    return removed_ids


def _merge_cover_lookup_task_with_notification(
    task_payload: dict[str, object] | None,
    notification_payload: dict[str, object] | None,
) -> dict[str, object] | None:
    serialized_task = serialize_cover_lookup_task_payload(task_payload) or {}
    serialized_notification = serialize_cover_lookup_task_payload(notification_payload) or {}
    persisted_generation = str(serialized_notification.get("search_generation") or "")
    if persisted_generation and (
        persisted_generation != str(serialized_task.get("search_generation") or "")
        or (is_terminal_cover_lookup_task(serialized_notification) and not is_terminal_cover_lookup_task(serialized_task))
        or ((serialized_notification.get("job_contract") or {}).get("job_kind") == "save_remote_selection"
            and (serialized_task.get("job_contract") or {}).get("job_kind") != "save_remote_selection")
    ):
        serialized_task = {}
    combined = {
        **serialized_notification,
        **serialized_task,
    }
    if not combined:
        return None
    combined["notification_action_taken"] = bool(
        combined.get("notification_action_taken")
        or serialized_notification.get("notification_action_taken")
    )
    completed_at = (
        str(serialized_task.get("notification_completed_at") or "").strip()
        or str(serialized_task.get("finished_at") or "").strip()
        or str(serialized_notification.get("notification_completed_at") or "").strip()
        or str(serialized_task.get("updated_at") or "").strip()
        or str(serialized_notification.get("finished_at") or "").strip()
        or str(serialized_notification.get("updated_at") or "").strip()
        or str(serialized_task.get("created_at") or "").strip()
        or str(serialized_notification.get("created_at") or "").strip()
    )
    if is_terminal_cover_lookup_task(combined):
        combined["notification_completed_at"] = completed_at or datetime.now(timezone.utc).isoformat()
        combined["notification_expires_at"] = ""
    else:
        combined["possible_matches"] = _bounded_active_cover_lookup_matches(
            [
                *(serialized_task.get("possible_matches") or []),
                *(serialized_notification.get("possible_matches") or []),
            ]
        )
        combined["notification_completed_at"] = ""
        combined["notification_expires_at"] = ""
        combined["notification_action_taken"] = False
    return combined


def read_cover_lookup_task(task_id: str, *, config: Mapping[str, object]) -> dict[str, object]:
    """Read the current durable execution while retaining live same-run progress."""
    if not task_id:
        return {}
    local = cover_lookup_result(task_id)
    if local and not str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip():
        return local
    persisted = load_cover_lookup_notification(dict(config), task_id)
    merged = _merge_cover_lookup_task_with_notification(local, persisted) or {}
    owner = local if all(local.get(key) == merged.get(key) for key in (
        "search_generation", "status", "job_contract",
    )) else (persisted or {})
    if owner.get("retained_candidate_count") and isinstance(owner.get("possible_matches"), list):
        # Detail reads retain the known retry inventory; list summaries stay bounded.
        merged["possible_matches"] = serialize_cover_lookup_task_payload(
            owner, include_retained_candidates=True,
        )["possible_matches"]
    return merged


def list_cover_lookup_tasks(*, config: Mapping[str, object] | None = None) -> list[dict[str, object]]:
    with _COVER_LOOKUP_TASKS_LOCK:
        live_items = [
            {
                key: value
                for key, value in task.items()
                if key not in {"cancel_event", "updated_albums", "updated_problematic_album", "service_job_result"}
            }
            for task in _COVER_LOOKUP_TASKS.values()
        ]
    live_items = [
        serialized
        for serialized in (serialize_cover_lookup_task_payload(item) for item in live_items)
        if serialized is not None and not bool(serialized.get("internal"))
    ]
    persisted_items = load_cover_lookup_notifications(config) if config is not None else []
    persisted_by_id = {
        str(item.get("id") or "").strip(): item
        for item in persisted_items
        if str(item.get("id") or "").strip()
    }
    merged_items: list[dict[str, object]] = []
    for item in live_items:
        task_id = str(item.get("id") or "").strip()
        merged = _merge_cover_lookup_task_with_notification(item, persisted_by_id.pop(task_id, None))
        if merged is not None:
            merged_items.append(merged)
    for item in persisted_by_id.values():
        merged = normalize_cover_lookup_notification_task(item)
        if merged is not None:
            merged_items.append(merged)
    merged_items.sort(key=_sort_cover_lookup_task_key, reverse=True)
    return merged_items


def _with_names_as_corrected_now(tasks: list[dict[str, object]], config: Mapping[str, object] | None) -> list[dict[str, object]]:
    """The listed tasks with their albums' names as corrected now, not as when each search ran. One keyed read."""
    albums = [payload for task in tasks if isinstance(payload := task.get("album_payload"), Mapping)]
    corrected = corrected_names(config, [album.get("album_id") or album.get("id") for album in albums])
    return [{**task, "album_payload": with_corrected_names(task["album_payload"], corrected)}
            if isinstance(task.get("album_payload"), Mapping) else task for task in tasks]


def list_cover_lookup_task_summaries(
    *, config: Mapping[str, object] | None = None
) -> list[dict[str, object]]:
    with _COVER_LOOKUP_TASKS_LOCK:
        live_items = [
            {
                key: value
                for key, value in task.items()
                if key
                not in {
                    "cancel_event",
                    "updated_albums",
                    "updated_problematic_album",
                    "service_job_result",
                }
            }
            for task in _COVER_LOOKUP_TASKS.values()
        ]
    live_items = [
        serialized
        for serialized in (
            serialize_cover_lookup_task_payload(item) for item in live_items
        )
        if serialized is not None and not bool(serialized.get("internal"))
    ]
    persisted_items = (
        load_cover_lookup_notification_summaries(dict(config))
        if config is not None
        else []
    )
    if config is not None:
        now = datetime.now(timezone.utc)
        # The rows read here are compact summaries, not stored tasks: interrupt
        # stale tasks in place, keeping each one's stored payload.
        if any(
            _interrupt_stale_cover_lookup_task(item, now=now) is not item
            for item in persisted_items
        ) and interrupt_stale_cover_lookup_notifications(
            dict(config),
            stale_before=now - STALE_COVER_LOOKUP_TIMEOUT,
            completed_at=now,
        ):
            persisted_items = load_cover_lookup_notification_summaries(dict(config))
    persisted_by_id = {
        str(item.get("id") or "").strip(): item
        for item in persisted_items
        if str(item.get("id") or "").strip()
    }
    summaries: list[dict[str, object]] = []
    for item in live_items:
        task_id = str(item.get("id") or "").strip()
        merged = _merge_cover_lookup_task_with_notification(
            item, persisted_by_id.pop(task_id, None)
        )
        if merged is not None:
            summaries.append(summarize_cover_lookup_task_for_list(merged))
    summaries.extend(
        summarize_cover_lookup_task_for_list(item)
        for item in persisted_by_id.values()
    )
    summaries.sort(key=_sort_cover_lookup_task_key, reverse=True)
    return _with_names_as_corrected_now(summaries, config)


def count_cover_lookup_task_notifications(
    *, config: Mapping[str, object]
) -> dict[str, int | str]:
    _reconcile_stale_cover_lookup_tasks(config=config)
    return count_cover_lookup_notifications(dict(config))


def load_cover_lookup_task_summary_page(
    *,
    config: Mapping[str, object],
    limit: int,
    cursor: str | None,
    active_only: bool,
    task_ids: tuple[str, ...] = (),
) -> dict[str, object]:
    _reconcile_stale_cover_lookup_tasks(config=config)
    page = load_cover_lookup_notification_summary_page(
        dict(config),
        limit=limit,
        cursor=cursor,
        active_only=active_only,
        task_ids=task_ids,
    )
    return {**page, "items": _with_names_as_corrected_now(page["items"], config)}


def _reconcile_stale_cover_lookup_tasks(
    *,
    config: Mapping[str, object],
    now: datetime | None = None,
) -> None:
    global _NEXT_STALE_COVER_LOOKUP_RECONCILIATION

    claimed_at = monotonic()
    with _STALE_COVER_LOOKUP_RECONCILIATION_LOCK:
        if claimed_at < _NEXT_STALE_COVER_LOOKUP_RECONCILIATION:
            return
        _NEXT_STALE_COVER_LOOKUP_RECONCILIATION = (
            claimed_at + _STALE_COVER_LOOKUP_RECONCILIATION_SECONDS
        )

    current_time = now or datetime.now(timezone.utc)
    interrupted_snapshots: list[tuple[dict[str, object], int]] = []
    try:
        with _COVER_LOOKUP_TASKS_LOCK:
            for task_id, task in _COVER_LOOKUP_TASKS.items():
                interrupted = _interrupt_stale_cover_lookup_task(task, now=current_time)
                if interrupted is task:
                    continue
                cancel_event = _COVER_LOOKUP_CANCEL_EVENTS.get(task_id)
                if cancel_event is not None:
                    cancel_event.set()
                task.clear()
                task.update(interrupted)
                task_revision = _COVER_LOOKUP_TASK_REVISIONS.get(task_id, 0) + 1
                _COVER_LOOKUP_TASK_REVISIONS[task_id] = task_revision
                interrupted_snapshots.append((dict(task), task_revision))

        _save_cover_lookup_notification_tasks(interrupted_snapshots, config=config, guard_search_generation=True)

        interrupt_stale_cover_lookup_notifications(
            dict(config),
            stale_before=current_time - STALE_COVER_LOOKUP_TIMEOUT,
            completed_at=current_time,
        )
    except Exception:
        with _STALE_COVER_LOOKUP_RECONCILIATION_LOCK:
            _NEXT_STALE_COVER_LOOKUP_RECONCILIATION = 0.0
        raise


def update_cover_lookup_task(
    task_id: str,
    *,
    config: Mapping[str, object] | None = None,
    expected_search_generation: str = "",
    **changes,
) -> None:
    task_snapshot: dict[str, object] | None = None
    task_revision = 0
    with _COVER_LOOKUP_TASKS_LOCK:
        if task_id not in _COVER_LOOKUP_TASKS and _COVER_LOOKUP_TASK_REVISIONS.get(task_id, 0) > 0:
            return
        task = _COVER_LOOKUP_TASKS.setdefault(task_id, {"id": task_id, "status": "pending"})
        if expected_search_generation and task.get("search_generation") != expected_search_generation:
            return
        current_job_contract = task.get("job_contract")
        requested_job_contract = changes.get("job_contract")
        current_job_kind = str(
            current_job_contract.get("job_kind")
            if isinstance(current_job_contract, Mapping)
            else ""
        ).strip()
        requested_job_kind = str(
            requested_job_contract.get("job_kind")
            if isinstance(requested_job_contract, Mapping)
            else ""
        ).strip()
        current_status = str(task.get("status") or "").strip().casefold()
        requested_status = str(changes.get("status") or "").strip().casefold()
        if current_job_kind == "save_remote_selection" and requested_job_kind == "candidate_lookup":
            return
        if (
            current_status in {"completed", "failed", "canceled"}
            and not requested_status
            and "possible_matches" in changes
        ):
            return
        if current_status == "canceled":
            if requested_status != "canceled":
                return
        if current_status == "failed" and not (
            requested_status in {"", "failed"}
            or (
                requested_status == "running"
                and requested_job_kind == "save_remote_selection"
            )
        ):
            return
        if current_status == "completed" and not (
            requested_status in {"", "completed"}
            or (
                requested_status == "running"
                and requested_job_kind == "save_remote_selection"
            )
        ):
            return
        if requested_status in {"pending", "running"}:
            changes.setdefault("updated_at", datetime.now(timezone.utc).isoformat())
        task.update(changes)
        task_snapshot = dict(task)
        task_revision = _COVER_LOOKUP_TASK_REVISIONS.get(task_id, 0) + 1
        _COVER_LOOKUP_TASK_REVISIONS[task_id] = task_revision
    if (
        is_terminal_cover_lookup_task(task_snapshot)
        or "possible_matches" in changes
        or (
            requested_status == "running"
            and requested_job_kind == "save_remote_selection"
        )
    ):
        _save_cover_lookup_notification_tasks(
            [(task_snapshot, task_revision)],
            config=config,
            guard_search_generation=bool(expected_search_generation),
        )
    _reclaim_terminal_internal_cover_lookup_task(task_id, task_snapshot)


def _reclaim_terminal_internal_cover_lookup_task(
    task_id: str,
    task_snapshot: Mapping[str, object] | None,
) -> None:
    if not (
        isinstance(task_snapshot, Mapping)
        and bool(task_snapshot.get("internal"))
        and is_terminal_cover_lookup_task(task_snapshot)
    ):
        return
    with _COVER_LOOKUP_TASKS_LOCK:
        current_task = _COVER_LOOKUP_TASKS.get(task_id)
        if not (
            isinstance(current_task, Mapping)
            and bool(current_task.get("internal"))
            and is_terminal_cover_lookup_task(current_task)
        ):
            return
        _COVER_LOOKUP_TASKS.pop(task_id, None)
    _COVER_LOOKUP_CANCEL_EVENTS.pop(task_id, None)
    _reclaim_cleared_cover_lookup_task_state(task_id)


def cover_lookup_admission_state(
    requested_track_paths: set[str], *, preferred_task_id: str = "",
) -> tuple[str, str]:
    paths = {_resolved_path_key(path) for path in requested_track_paths}
    if not paths:
        return "", ""
    # Resolving a path can ask the filesystem (slow on a network drive), so it runs after the task
    # lock is released: request routes take that lock to read a task and must never wait on disk.
    with _COVER_LOOKUP_TASKS_LOCK:
        candidates = [
            (task_id, task.get("status"), list(task.get("track_paths", [])))
            for task_id, task in _COVER_LOOKUP_TASKS.items()
            if not task.get("internal")
        ]
    finishing_task_id = ""
    for task_id, status, track_paths in candidates:
        if {_resolved_path_key(path) for path in track_paths} == paths:
            if status in {"pending", "running"}:
                return task_id, ""
            if _COVER_LOOKUP_FUTURES.get(task_id):
                finishing_task_id = task_id
        elif task_id == preferred_task_id and _COVER_LOOKUP_FUTURES.get(task_id):
            finishing_task_id = task_id
    return "", finishing_task_id


def _resolved_path_key(path: object) -> str:
    return os.path.normcase(str(Path(path).resolve(strict=False)))


def wait_for_cover_lookup_workers(task_id: str, timeout: float) -> bool:
    with _COVER_LOOKUP_WORKERS_CHANGED:
        return _COVER_LOOKUP_WORKERS_CHANGED.wait_for(
            lambda: not _COVER_LOOKUP_FUTURES.get(task_id), timeout=timeout,
        )


def _reusable_cover_lookup_task(
    requested_track_paths: set[str],
    *,
    config: Mapping[str, object] | None,
    preferred_task_id: str = "",
    allow_preferred_path_rebind: bool = False,
    requested_manual_urls: list[str] | None = None,
) -> dict[str, object] | None:
    def path_key(value: object) -> str:
        text = str(value or "").strip()
        return os.path.normcase(str(Path(text).resolve(strict=False))) if text else ""

    normalized_paths = sorted(set(filter(None, (path_key(path) for path in requested_track_paths))))
    if not normalized_paths:
        return None
    normalized_manual_urls = sorted({
        str(url or "").strip()
        for url in (requested_manual_urls or [])
        if str(url or "").strip()
    })
    with _COVER_LOOKUP_TASKS_LOCK:
        busy_ids = {task_id for task_id, futures in _COVER_LOOKUP_FUTURES.items() if futures}
        tasks_by_id = {
            str(task.get("id") or ""): dict(task)
            for task in _COVER_LOOKUP_TASKS.values()
            if str(task.get("id") or "")
        }
    if config is not None:
        persisted_task = (
            load_cover_lookup_notification(config, preferred_task_id)
            if preferred_task_id else load_reusable_cover_lookup_notification(
                config, requested_track_paths,
                manual_urls=normalized_manual_urls,
                excluded_task_ids=busy_ids | {
                    task_id for task_id, task in tasks_by_id.items()
                    if not is_terminal_cover_lookup_task(task)
                },
            )
        )
        if persisted_task:
            tasks_by_id.setdefault(str(persisted_task["id"]), persisted_task)
    fallback = None
    for task in sorted(tasks_by_id.values(), key=_sort_cover_lookup_task_key, reverse=True):
        task_id = str(task.get("id") or "")
        task_manual_urls = sorted({
            str(url or "").strip()
            for url in (task.get("manual_urls") or [])
            if str(url or "").strip()
        })
        if (
            task_id not in busy_ids
            and (
                task_id == preferred_task_id
                or not preferred_task_id
            )
            and not bool(task.get("internal"))
            and is_terminal_cover_lookup_task(task)
            and (
                (allow_preferred_path_rebind and bool(preferred_task_id))
                or sorted(set(filter(None, (path_key(path) for path in (task.get("track_paths") or []))))) == normalized_paths
            )
        ):
            if preferred_task_id or task_manual_urls == normalized_manual_urls:
                return task
            if fallback is None:
                fallback = task
    return fallback


def create_cover_lookup_task(*args, **kwargs) -> tuple[str, Event]:
    task_id, cancel_event, _claimed = _create_cover_lookup_task(*args, **kwargs)
    return task_id, cancel_event


def admit_cover_lookup_task(*args, **kwargs) -> tuple[str, Event, bool]:
    return _create_cover_lookup_task(*args, **kwargs, claim_shared=True)


def _create_cover_lookup_task(
    album: dict[str, object],
    requested_track_paths: set[str],
    manual_urls: list[str] | None = None,
    *,
    internal: bool = False,
    config: Mapping[str, object] | None = None,
    preferred_task_id: str = "",
    allow_preferred_path_rebind: bool = False,
    claim_shared: bool = False,
) -> tuple[str, Event, bool]:
    preferred_task_id = str(preferred_task_id or "").strip()
    reusable_task = None if internal else _reusable_cover_lookup_task(
        requested_track_paths,
        config=config,
        preferred_task_id=preferred_task_id,
        allow_preferred_path_rebind=allow_preferred_path_rebind,
        requested_manual_urls=manual_urls,
    )
    reusable_task_id = str(reusable_task["id"]) if reusable_task else ""
    task_id = reusable_task_id or uuid.uuid4().hex
    created_at = datetime.now(timezone.utc).isoformat()
    notification_order_at = (
        _sort_cover_lookup_task_key(reusable_task)[0] if reusable_task else created_at
    )
    cancel_event = Event()
    task_payload = dict(
        id=task_id,
        status="pending",
        type="cover-art-lookup",
        internal=bool(internal and not reusable_task_id),
        artist=str(album.get("album_artist") or ""),
        album=str(album.get("name") or album.get("album") or ""),
        year=album.get("year"),
        album_payload=album,
        track_paths=sorted(requested_track_paths),
        progress=0,
        progress_label="Queued",
        created_at=created_at,
        notification_order_at=notification_order_at,
        started_at="",
        finished_at="",
        message="",
        result_kind="",
        notification_action_taken=False,
        notification_completed_at="",
        notification_expires_at="",
        manual_urls=[str(item or "").strip() for item in (manual_urls or []) if str(item or "").strip()],
        job_contract=build_cover_lookup_job_contract("candidate_lookup"),
        possible_matches=list((reusable_task or {}).get("possible_matches") or []),
        retained_candidate_count=len((reusable_task or {}).get("possible_matches") or []),
        best_candidate_id=str((reusable_task or {}).get("best_candidate_id") or ""),
        candidate_revision=(reusable_task or {}).get("candidate_revision", 0),
        candidate_updated_at=str((reusable_task or {}).get("candidate_updated_at") or ""),
        selected_candidate_id="",
        caa_empty_notice=False,
        cancel_requested=False,
        search_generation=str((reusable_task or {}).get("search_generation") or ""),
    )
    claimed = True
    shared_admission = bool(claim_shared and config is not None and not internal
                            and str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip())
    if shared_admission:
        task_payload, claimed = admit_cover_lookup_notification(
            dict(config), task_payload, preferred_task_id=preferred_task_id,
            allow_preferred_path_rebind=allow_preferred_path_rebind,
        )
        task_id = str(task_payload["id"])
        if not claimed:
            return task_id, cancel_event, False
    with _COVER_LOOKUP_TASKS_LOCK:
        _COVER_LOOKUP_TASKS[task_id] = task_payload
        _COVER_LOOKUP_TASK_REVISIONS[task_id] = _COVER_LOOKUP_TASK_REVISIONS.get(task_id, 0) + 1
        task_revision = _COVER_LOOKUP_TASK_REVISIONS[task_id]
        _COVER_LOOKUP_CANCEL_EVENTS[task_id] = cancel_event
    if not shared_admission:
        _save_cover_lookup_notification_tasks([(task_payload, task_revision)], config=config)
    return task_id, cancel_event, claimed


def _reclaim_cleared_cover_lookup_task_state(task_id: str) -> None:
    with _COVER_LOOKUP_TASKS_LOCK:
        if task_id in _COVER_LOOKUP_TASKS or _COVER_LOOKUP_FUTURES.get(task_id):
            return
        persistence_lock = _COVER_LOOKUP_PERSISTENCE_LOCKS.get(task_id)
        if persistence_lock is None:
            _COVER_LOOKUP_TASK_REVISIONS.pop(task_id, None)
            return
    with persistence_lock:
        with _COVER_LOOKUP_TASKS_LOCK:
            if task_id in _COVER_LOOKUP_TASKS or _COVER_LOOKUP_FUTURES.get(task_id):
                return
            if _COVER_LOOKUP_PERSISTENCE_LOCKS.get(task_id) is not persistence_lock:
                return
            _COVER_LOOKUP_TASK_REVISIONS.pop(task_id, None)
            _COVER_LOOKUP_PERSISTENCE_LOCKS.pop(task_id, None)


def register_cover_lookup_future(
    task_id: str,
    future: Future,
    *,
    config: Mapping[str, object] | None = None,
) -> None:
    with _COVER_LOOKUP_TASKS_LOCK:
        _COVER_LOOKUP_FUTURES.setdefault(task_id, set()).add(future)
        task = _COVER_LOOKUP_TASKS.get(task_id) or {}
        job_contract = task.get("job_contract")
        expected_job_kind = str(
            job_contract.get("job_kind") if isinstance(job_contract, Mapping) else ""
        ).strip()
    future.add_done_callback(
        lambda completed_future: _finish_cover_lookup_future(
            task_id,
            completed_future,
            config=config,
            expected_job_kind=expected_job_kind,
        )
    )


def _finish_cover_lookup_future(
    task_id: str,
    future: Future,
    *,
    config: Mapping[str, object] | None,
    expected_job_kind: str,
) -> None:
    worker_failed = not future.cancelled() and future.exception() is not None
    try:
        current_task = cover_lookup_result(task_id)
        if not worker_failed or not current_task or is_terminal_cover_lookup_task(current_task):
            return
        current_job_contract = current_task.get("job_contract")
        current_job_kind = str(
            current_job_contract.get("job_kind")
            if isinstance(current_job_contract, Mapping)
            else ""
        ).strip()
        if current_job_kind != expected_job_kind:
            return
        request_cover_lookup_task_stop(task_id)
        save_failed = current_job_kind == "save_remote_selection"
        update_cover_lookup_task(
            task_id,
            config=config,
            status="failed",
            progress=100,
            progress_label="Save failed" if save_failed else "Interrupted",
            result_kind="save-failed" if save_failed else "interrupted",
            finished_at=datetime.now(timezone.utc).isoformat(),
            message=(
                "Cover save worker stopped before it could finish."
                if save_failed
                else "Cover art lookup worker stopped before it could finish."
            ),
        )
    finally:
        discard_cover_lookup_future(task_id, future)


def discard_cover_lookup_future(task_id: str, future: Future | None = None) -> None:
    with _COVER_LOOKUP_TASKS_LOCK:
        registered_futures = _COVER_LOOKUP_FUTURES.get(task_id)
        if registered_futures is not None:
            if future is not None:
                registered_futures.discard(future)
            else:
                completed_futures = {
                    registered_future
                    for registered_future in registered_futures
                    if registered_future.done()
                }
                registered_futures.difference_update(completed_futures)
            if not registered_futures:
                _COVER_LOOKUP_FUTURES.pop(task_id, None)
                _COVER_LOOKUP_WORKERS_CHANGED.notify_all()
    _reclaim_cleared_cover_lookup_task_state(task_id)


def request_cover_lookup_task_stop(task_id: str) -> bool:
    cancel_event = _COVER_LOOKUP_CANCEL_EVENTS.get(str(task_id or "").strip())
    if cancel_event is None:
        return False
    cancel_event.set()
    return True


COVER_LOOKUP_CANCELED = "canceled"
COVER_LOOKUP_ALREADY_FINISHED = "finished"
COVER_LOOKUP_TASK_MISSING = "missing"


def claim_cover_lookup_completion(task_id: str, cancel_event: Event) -> bool:
    """The worker's last step before it writes its result: False when a cancel came first, so it ends canceled.

    Decided under the task lock, as a cancel is, so a cancel accepted there is never overwritten by "completed",
    and a cancel after the claim answers that the search had already finished.
    """
    with _COVER_LOOKUP_TASKS_LOCK:
        if cancel_event.is_set():
            return False
        _COVER_LOOKUP_COMPLETION_CLAIMS.add(cancel_event)
        return True


def cancel_cover_lookup_task(task_id: str, *, config: Mapping[str, object] | None = None) -> str:
    with _COVER_LOOKUP_TASKS_LOCK:
        cancel_event = _COVER_LOOKUP_CANCEL_EVENTS.get(task_id)
        task = _COVER_LOOKUP_TASKS.get(task_id)
        if cancel_event is None or task is None:
            return COVER_LOOKUP_TASK_MISSING
        status = str(task.get("status") or "").strip().casefold()
        # Finished, or its worker is already writing its result: the cancel changes nothing.
        if status in _TERMINAL_COVER_LOOKUP_STATUSES or cancel_event in _COVER_LOOKUP_COMPLETION_CLAIMS:
            return COVER_LOOKUP_ALREADY_FINISHED
        # From here the worker can no longer claim its completion (claim_cover_lookup_completion).
        cancel_event.set()
    if status != "pending":
        # A running search finishes its current step, then ends canceled.
        update_cover_lookup_task(
            task_id,
            config=config,
            cancel_requested=True,
            progress_label="Canceling...",
            message="Cancel requested. Finishing the current step...",
        )
        return COVER_LOOKUP_CANCELED
    # Pending: it ends canceled now, and a worker that had not started never runs it.
    with _COVER_LOOKUP_TASKS_LOCK:
        futures = list(_COVER_LOOKUP_FUTURES.get(task_id, set()))
    canceled_future = next((future for future in futures if future.cancel()), None)
    update_cover_lookup_task(
        task_id,
        config=config,
        cancel_requested=True,
        status="canceled",
        progress=100,
        progress_label="Canceled",
        finished_at=datetime.now(timezone.utc).isoformat(),
        message=(
            "Cover art lookup canceled before it started."
            if canceled_future is not None
            else "Cover art lookup canceled."
        ),
    )
    if canceled_future is not None:
        discard_cover_lookup_future(task_id, canceled_future)
    else:
        for future in futures:
            if future.done():
                discard_cover_lookup_future(task_id, future)
    return COVER_LOOKUP_CANCELED


def cancel_cover_lookup_task_payload(
    task_id: str,
    *,
    config: Mapping[str, object] | None = None,
) -> tuple[str, dict[str, object] | None]:
    """The cancel's outcome and the task as it now stands (None when there is no such task)."""
    normalized_task_id = str(task_id or "").strip()
    if not normalized_task_id:
        return COVER_LOOKUP_TASK_MISSING, None
    outcome = cancel_cover_lookup_task(normalized_task_id, config=config)
    if outcome == COVER_LOOKUP_TASK_MISSING:
        return outcome, None
    return outcome, serialize_cover_lookup_task_payload(cover_lookup_result(normalized_task_id))


def clear_completed_cover_lookup_tasks(
    task_ids: list[str] | None = None,
    *,
    config: Mapping[str, object] | None = None,
    actioned_only: bool = False,
) -> int:
    normalized_task_ids = {
        str(task_id or "").strip()
        for task_id in (task_ids or [])
        if str(task_id or "").strip()
    }
    if task_ids is not None and not normalized_task_ids:
        return 0
    removed_task_ids: list[str] = []
    with _COVER_LOOKUP_TASKS_LOCK:
        for task_id, task in list(_COVER_LOOKUP_TASKS.items()):
            if normalized_task_ids and task_id not in normalized_task_ids:
                continue
            status = str((task or {}).get("status") or "").strip().casefold()
            if status not in _TERMINAL_COVER_LOOKUP_STATUSES:
                continue
            if actioned_only and not _is_actioned_cover_lookup_notification(task):
                continue
            removed_task_ids.append(task_id)
            _COVER_LOOKUP_TASKS.pop(task_id, None)
            _COVER_LOOKUP_TASK_REVISIONS[task_id] = _COVER_LOOKUP_TASK_REVISIONS.get(task_id, 0) + 1
    for task_id in removed_task_ids:
        _COVER_LOOKUP_CANCEL_EVENTS.pop(task_id, None)
    persisted_task_ids = normalized_task_ids
    if actioned_only and config is not None:
        persisted_task_ids = {
            str(item.get("id") or "").strip()
            for item in load_cover_lookup_notifications(config)
            if str(item.get("id") or "").strip()
            and (not normalized_task_ids or str(item.get("id") or "").strip() in normalized_task_ids)
            and _is_actioned_cover_lookup_notification(item)
        }
    persisted_removed_ids = _remove_cover_lookup_notification_tasks(
        set(removed_task_ids) | persisted_task_ids,
        config=config,
    )
    cleared_task_ids = set(removed_task_ids) | persisted_removed_ids
    for task_id in cleared_task_ids:
        _reclaim_cleared_cover_lookup_task_state(task_id)
    return len(cleared_task_ids)


def _cover_lookup_task_track_path_keys(task: Mapping[str, object]) -> set[str]:
    paths = task.get("track_paths") or []
    album_payload = task.get("album_payload")
    if not paths and isinstance(album_payload, Mapping):
        paths = [
            track.get("path")
            for track in album_payload.get("tracks", [])
            if isinstance(track, Mapping)
        ]
    return {
        os.path.normcase(str(Path(text).resolve(strict=False)))
        for value in paths
        if (text := str(value or "").strip())
    }


def mark_cover_lookup_notifications_action_taken_for_track_paths(
    track_paths: set[str],
    *,
    config: Mapping[str, object],
) -> list[dict[str, object]]:
    requested_paths = _cover_lookup_task_track_path_keys({"track_paths": track_paths})
    if not requested_paths:
        return []
    tasks_by_id = {
        str(task.get("id") or "").strip(): task
        for task in load_cover_lookup_notifications(config)
        if str(task.get("id") or "").strip()
    }
    with _COVER_LOOKUP_TASKS_LOCK:
        for task in _COVER_LOOKUP_TASKS.values():
            task_id = str(task.get("id") or "").strip()
            if task_id:
                tasks_by_id[task_id] = _merge_cover_lookup_task_with_notification(task, tasks_by_id.get(task_id))
    matching_tasks = [
        task
        for task in tasks_by_id.values()
        if not bool(task.get("internal"))
        and _cover_lookup_task_track_path_keys(task) == requested_paths
    ]
    if any(not is_terminal_cover_lookup_task(task) for task in matching_tasks):
        return []
    return mark_cover_lookup_tasks_notification_action_taken(
        [str(task.get("id") or "") for task in matching_tasks],
        config=config,
    )


def mark_cover_lookup_task_notification_action_taken(
    task_id: str,
    *,
    config: Mapping[str, object] | None = None,
    selected_candidate_id: str = "",
) -> dict[str, object] | None:
    marked = mark_cover_lookup_tasks_notification_action_taken(
        [task_id], config=config, selected_candidate_id=selected_candidate_id,
    )
    return marked[0] if marked else None


def bind_cover_lookup_task_to_album(
    task_id: str,
    album: Mapping[str, object],
    track_paths: set[str],
    *,
    config: Mapping[str, object] | None = None,
) -> dict[str, object] | None:
    """The split release the user chose for a notification becomes its album, for good. Owner (2026-12-11):
    reopening the notification, on any page, then opens that release's lookup; only a later split or merge of
    those tracks asks again. Reads and writes this one task."""
    task_id = str(task_id or "").strip()
    paths = sorted(str(path) for path in track_paths if str(path or "").strip())
    if not task_id or not paths:
        return None
    changes = {
        "artist": str(album.get("album_artist") or ""),
        "album": str(album.get("name") or album.get("album") or ""),
        "year": album.get("year"),
        "album_payload": dict(album),
        "track_paths": paths,
    }
    task_revision = 0
    local_task = None
    with _COVER_LOOKUP_TASKS_LOCK:
        task = _COVER_LOOKUP_TASKS.get(task_id)
        if isinstance(task, dict):
            task.update(changes)
            task_revision = _COVER_LOOKUP_TASK_REVISIONS.get(task_id, 0) + 1
            _COVER_LOOKUP_TASK_REVISIONS[task_id] = task_revision
            local_task = dict(task)
    persisted = load_cover_lookup_notification(dict(config), task_id) if config is not None else None
    source_task = _merge_cover_lookup_task_with_notification(local_task, persisted)
    if source_task is None:
        return None
    bound = _normalize_cover_lookup_persisted_task({**source_task, **changes})
    if bound is None:
        return None
    if not task_revision:
        with _COVER_LOOKUP_TASKS_LOCK:
            task_revision = _COVER_LOOKUP_TASK_REVISIONS.get(task_id, 0) + 1
            _COVER_LOOKUP_TASK_REVISIONS[task_id] = task_revision
    _save_cover_lookup_notification_tasks([(bound, task_revision)], config=config, guard_search_generation=True)
    return bound


def mark_cover_lookup_tasks_notification_action_taken(
    task_ids: list[str],
    *,
    config: Mapping[str, object] | None = None,
    selected_candidate_id: str = "",
) -> list[dict[str, object]]:
    """Mark terminal tasks as acted on, reading and writing the store once, optionally naming the chosen candidate.

    A task still searching in this process keeps the mark for its own end, and is returned as it was when it did."""
    chosen = {"selected_candidate_id": selected_candidate_id} if selected_candidate_id else {}
    normalized_task_ids = list(dict.fromkeys(
        task_id for value in task_ids if (task_id := str(value or "").strip())
    ))
    if not normalized_task_ids:
        return []
    updated_tasks: dict[str, tuple[dict[str, object], int]] = {}
    kept_for_search_end: dict[str, dict[str, object]] = {}
    with _COVER_LOOKUP_TASKS_LOCK:
        for task_id in normalized_task_ids:
            task = _COVER_LOOKUP_TASKS.get(task_id)
            if not isinstance(task, dict):
                continue
            if not is_terminal_cover_lookup_task(task):
                # A cover chosen while this search still runs (FTC-COVERS-037): the search's own end writes it.
                task["notification_action_taken"] = True
                task.update(chosen)
                kept_for_search_end[task_id] = serialize_cover_lookup_task_payload(task)
                continue
            task["notification_action_taken"] = True
            task.update(chosen)
            if not str(task.get("notification_completed_at") or "").strip():
                task["notification_completed_at"] = (
                    str(task.get("finished_at") or "").strip()
                    or str(task.get("created_at") or "").strip()
                    or datetime.now(timezone.utc).isoformat()
                )
            task["notification_expires_at"] = ""
            task_revision = _COVER_LOOKUP_TASK_REVISIONS.get(task_id, 0) + 1
            _COVER_LOOKUP_TASK_REVISIONS[task_id] = task_revision
            updated_tasks[task_id] = (dict(task), task_revision)
    persisted_by_id = {
        str(item.get("id") or "").strip(): item
        for item in (load_cover_lookup_notifications(config) if config is not None else [])
    }
    marked: list[dict[str, object]] = []
    snapshots: list[tuple[dict[str, object], int]] = []
    for task_id in normalized_task_ids:
        if task_id in kept_for_search_end:
            marked.append(kept_for_search_end[task_id])
            continue
        updated_task, task_revision = updated_tasks.get(task_id, (None, 0))
        # A newer search's stored notification wins over this process's older task.
        source_task = _merge_cover_lookup_task_with_notification(updated_task, persisted_by_id.get(task_id))
        if source_task is None or not is_terminal_cover_lookup_task(source_task):
            continue
        merged = normalize_cover_lookup_notification_task(
            {
                **source_task,
                **chosen,
                "notification_action_taken": True,
                "notification_expires_at": "",
            }
        )
        if merged is None:
            continue
        if task_revision == 0:
            with _COVER_LOOKUP_TASKS_LOCK:
                task_revision = _COVER_LOOKUP_TASK_REVISIONS.get(task_id, 0) + 1
                _COVER_LOOKUP_TASK_REVISIONS[task_id] = task_revision
        marked.append(merged)
        snapshots.append((merged, task_revision))
    _save_cover_lookup_notification_tasks(snapshots, config=config, guard_search_generation=True)
    return marked


def finalize_cover_lookup_task_canceled(
    task_id: str,
    *,
    config: Mapping[str, object] | None = None,
    expected_search_generation: str = "",
) -> dict[str, object]:
    payload = cover_lookup_result(task_id)
    update_cover_lookup_task(
        task_id,
        config=config,
        expected_search_generation=expected_search_generation,
        job_contract=build_cover_lookup_job_contract("candidate_lookup"),
        status="canceled",
        progress=100,
        progress_label="Canceled",
        finished_at=datetime.now(timezone.utc).isoformat(),
        message=str(payload.get("message") or "Cover art lookup canceled."),
    )
    return cover_lookup_result(task_id)


def reset_cover_lookup_runtime_state() -> None:
    global _NEXT_STALE_COVER_LOOKUP_RECONCILIATION
    with _COVER_LOOKUP_TASKS_LOCK:
        _COVER_LOOKUP_TASKS.clear()
        _COVER_LOOKUP_TASK_REVISIONS.clear()
        _COVER_LOOKUP_PERSISTENCE_LOCKS.clear()
    with _STALE_COVER_LOOKUP_RECONCILIATION_LOCK:
        _NEXT_STALE_COVER_LOOKUP_RECONCILIATION = 0.0
    _COVER_LOOKUP_CANCEL_EVENTS.clear()
    _COVER_LOOKUP_COMPLETION_CLAIMS.clear()
    _COVER_LOOKUP_FUTURES.clear()
