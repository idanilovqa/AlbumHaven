from __future__ import annotations

"""Phase 3 owner for shared save-task lifecycle state.

Repair and tag-edit flows can keep their request parsing elsewhere, but the
registry, async execution handoff, and finalization bookkeeping live here.
"""

import asyncio
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import Future
from contextlib import nullcontext
from datetime import datetime, timezone
import os
from functools import lru_cache
from pathlib import Path
from threading import Event, Lock
from time import perf_counter
import uuid

from music_app.services.cache import (
    _AUTHORITATIVE_COVER_FIELDS,
    _rebase_non_cover_cache_entry_changes,
    save_cache_to_disk_for_config,
)
from music_app.services.library_roots import library_root_cache_identity
from music_app.services.edit_state import affected_album_track_paths
from music_app.services.library_album_index import merge_file_cache_entries
from music_app.services.non_album_view_payloads import album_container_sibling_entries
from music_app.services.edit_tag_timings import EditTagTimingRecorder, collect_persistence_stages
from music_app.services.metadata import normalize_exception_value
from music_app.services.runtime_shutdown import create_daemon_executor


JsonDict = dict[str, object]
StateProvider = Callable[[], dict[str, object]]
AppEventLogger = Callable[..., None]
AlbumStateRebuilder = Callable[[dict[str, object], dict[str, JsonDict], dict[str, JsonDict], set[str], set[str]], None]
RelationViewBuilder = Callable[[list[object], dict[str, object]], dict[str, object]]
CacheSaveScheduler = Callable[
    ...,
    Future[dict[str, object] | None] | None,
]
StateMutationGuard = Callable[[Callable[[], object]], object]
LogHistoryAppender = Callable[[dict[str, object], dict[str, object]], None]
AlbumFinder = Callable[[set[str]], list[JsonDict]]
ProblematicAlbumFinder = Callable[[set[str]], JsonDict | None]
StructuralTagEditPersister = Callable[..., dict[str, object]]
StructuralTagEditCompensator = Callable[..., None]
ScopedPersistenceFailureRecorder = Callable[[bool, object], object]


_SAVE_TASK_EXECUTOR = create_daemon_executor(max_workers=2, thread_name_prefix="albumhaven-save-task")
_STRUCTURAL_TAG_EDIT_EXECUTOR = create_daemon_executor(
    max_workers=4,
    thread_name_prefix="albumhaven-structural-tag-edit",
)
_SAVE_TASKS: dict[str, JsonDict] = {}
_SAVE_TASKS_LOCK = Lock()
_MISSING_STRUCTURAL_FIELD = object()


class StructuralTagEditReservation:
    def __init__(
        self,
        manager: "StructuralTagEditReservationManager",
        resource_keys: frozenset[str],
    ) -> None:
        self._manager = manager
        self._resource_keys = resource_keys
        self._release_lock = Lock()
        self._released = False

    def release(self) -> None:
        with self._release_lock:
            if self._released:
                return
            self._released = True
        self._manager.release(self._resource_keys)


class _StructuralTagEditReservationWaiter:
    def __init__(
        self,
        ticket: int,
        resource_keys: frozenset[str],
        signal_grant: Callable[[], None],
    ) -> None:
        self.ticket = ticket
        self.resource_keys = resource_keys
        self.signal_grant = signal_grant
        self.granted = False


class StructuralTagEditReservationManager:
    """Fair reservations for overlapping album identities and track paths."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._next_ticket = 0
        self._waiting: list[_StructuralTagEditReservationWaiter] = []
        self._active_resources: set[str] = set()

    @staticmethod
    def _normalize_resource_keys(
        resource_keys: set[str] | frozenset[str],
    ) -> frozenset[str]:
        normalized_keys = frozenset(
            str(key or "").strip()
            for key in resource_keys
            if str(key or "").strip()
        )
        if not normalized_keys:
            raise ValueError(
                "Structural tag edits require at least one reservation resource."
            )
        return normalized_keys

    @staticmethod
    def _signal_grants(
        waiters: list[_StructuralTagEditReservationWaiter],
    ) -> None:
        for waiter in waiters:
            waiter.signal_grant()

    def _grant_available_locked(
        self,
    ) -> list[_StructuralTagEditReservationWaiter]:
        granted: list[_StructuralTagEditReservationWaiter] = []
        for waiter in list(self._waiting):
            if self._active_resources & waiter.resource_keys:
                continue
            if any(
                earlier.ticket < waiter.ticket
                and bool(earlier.resource_keys & waiter.resource_keys)
                for earlier in self._waiting
            ):
                continue
            self._waiting.remove(waiter)
            self._active_resources.update(waiter.resource_keys)
            waiter.granted = True
            granted.append(waiter)
        return granted

    def _register(
        self,
        resource_keys: set[str] | frozenset[str],
        signal_grant: Callable[[], None],
    ) -> _StructuralTagEditReservationWaiter:
        normalized_keys = self._normalize_resource_keys(resource_keys)
        with self._lock:
            ticket = self._next_ticket
            self._next_ticket += 1
            waiter = _StructuralTagEditReservationWaiter(
                ticket,
                normalized_keys,
                signal_grant,
            )
            self._waiting.append(waiter)
            granted = self._grant_available_locked()
        self._signal_grants(granted)
        return waiter

    def _cancel_waiter(
        self,
        waiter: _StructuralTagEditReservationWaiter,
    ) -> None:
        with self._lock:
            if waiter in self._waiting:
                self._waiting.remove(waiter)
            elif waiter.granted:
                waiter.granted = False
                self._active_resources.difference_update(waiter.resource_keys)
            granted = self._grant_available_locked()
        self._signal_grants(granted)

    def acquire(
        self,
        resource_keys: set[str] | frozenset[str],
        *,
        cancel_event: Event | None = None,
    ) -> StructuralTagEditReservation | None:
        granted = Event()
        waiter = self._register(resource_keys, granted.set)
        try:
            while not granted.wait(timeout=0.1):
                if cancel_event is not None and cancel_event.is_set():
                    self._cancel_waiter(waiter)
                    return None
        except BaseException:
            self._cancel_waiter(waiter)
            raise
        if cancel_event is not None and cancel_event.is_set():
            self._cancel_waiter(waiter)
            return None
        return StructuralTagEditReservation(self, waiter.resource_keys)

    async def acquire_async(
        self,
        resource_keys: set[str] | frozenset[str],
    ) -> StructuralTagEditReservation:
        loop = asyncio.get_running_loop()
        granted = loop.create_future()

        def complete_grant() -> None:
            if not granted.done():
                granted.set_result(None)

        waiter = self._register(
            resource_keys,
            lambda: loop.call_soon_threadsafe(complete_grant),
        )
        try:
            await granted
        except BaseException:
            self._cancel_waiter(waiter)
            raise
        return StructuralTagEditReservation(self, waiter.resource_keys)

    def release(self, resource_keys: frozenset[str]) -> None:
        with self._lock:
            self._active_resources.difference_update(resource_keys)
            granted = self._grant_available_locked()
        self._signal_grants(granted)


_STRUCTURAL_TAG_EDIT_RESERVATIONS = StructuralTagEditReservationManager()


def structural_tag_edit_resource_keys(
    source_album_identity: object,
    track_paths: set[str],
    destination_album_identities: set[str] | None = None,
) -> set[str]:
    keys: set[str] = set()
    album_identities = {
        str(source_album_identity or "").strip().casefold(),
        *{
            str(identity or "").strip().casefold()
            for identity in (destination_album_identities or set())
        },
    }
    keys.update(
        f"album:{identity}"
        for identity in album_identities
        if identity
    )
    for raw_path in track_paths:
        path = str(raw_path or "").strip()
        if not path:
            continue
        keys.add(
            f"path:{os.path.normcase(str(Path(path).resolve(strict=False)))}"
        )
    return keys


def acquire_structural_tag_edit_reservation(
    resource_keys: set[str],
    *,
    cancel_event: Event | None = None,
) -> StructuralTagEditReservation | None:
    return _STRUCTURAL_TAG_EDIT_RESERVATIONS.acquire(
        resource_keys,
        cancel_event=cancel_event,
    )


async def acquire_structural_tag_edit_reservation_async(
    resource_keys: set[str],
) -> StructuralTagEditReservation:
    return await _STRUCTURAL_TAG_EDIT_RESERVATIONS.acquire_async(resource_keys)


def _rebase_committed_structural_entry_changes(
    *,
    baseline_file_cache: dict[str, JsonDict],
    changed_entries: dict[str, JsonDict],
    latest_file_cache: dict[str, JsonDict],
) -> dict[str, JsonDict]:
    """Apply committed structural intent while preserving latest unrelated state."""
    rebased_file_cache = dict(latest_file_cache)
    for path, requested_entry in changed_entries.items():
        baseline_entry = baseline_file_cache.get(path)
        latest_entry = latest_file_cache.get(path)
        if not isinstance(baseline_entry, dict):
            raise RuntimeError(
                "Structural runtime refresh is missing the request baseline "
                f"for {path!r}."
            )
        if not isinstance(latest_entry, dict):
            raise RuntimeError(
                "Structural runtime refresh cannot resolve the committed path "
                f"{path!r}."
            )
        rebased_entry = dict(latest_entry)
        for key in set(baseline_entry) | set(requested_entry):
            if key in _AUTHORITATIVE_COVER_FIELDS:
                continue
            baseline_value = baseline_entry.get(key, _MISSING_STRUCTURAL_FIELD)
            requested_value = requested_entry.get(
                key,
                _MISSING_STRUCTURAL_FIELD,
            )
            if requested_value == baseline_value:
                continue
            if requested_value is _MISSING_STRUCTURAL_FIELD:
                rebased_entry.pop(key, None)
            else:
                rebased_entry[key] = requested_value
        rebased_file_cache[path] = rebased_entry
    return rebased_file_cache


def _live_file_cache_entries(
    file_cache: Mapping[str, JsonDict],
    baseline_file_cache: dict[str, JsonDict],
    paths: Iterable[str],
) -> dict[str, JsonDict]:
    """The live entries of `paths`, a path the live cache lacks read from its
    request baseline; the rest of the cache is never walked or copied."""
    return {
        path: entry
        for path in paths
        if (entry := file_cache.get(path, baseline_file_cache.get(path))) is not None
    }


def _structurally_inherited_cover_entries(
    *,
    file_cache: Mapping[str, JsonDict],
    candidate_paths: Iterable[str],
    previous_file_entries: dict[str, JsonDict],
    updated_file_entries: dict[str, JsonDict],
    changed_paths: set[str],
) -> dict[str, JsonDict]:
    """The candidate entries that share a changed track's album and cover,
    marked as inheriting that cover."""
    def album_identity(entry: object) -> tuple[str, str] | None:
        if not isinstance(entry, dict) or not str(entry.get("cover_path") or "").strip():
            return None
        return (
            " ".join(str(entry.get("album_artist") or "").casefold().split()),
            " ".join(str(entry.get("album") or "").casefold().split()),
        )

    @lru_cache(maxsize=None)
    def resolved_cover(cover_path: str) -> str:
        return os.path.normcase(str(Path(cover_path).resolve(strict=False)))

    def cover_identity(entry: dict) -> tuple[str, str, str]:
        return (*album_identity(entry), resolved_cover(str(entry["cover_path"]).strip()))

    inherited_identities = {
        cover_identity(entry)
        for path in changed_paths
        for entries in (previous_file_entries, updated_file_entries)
        if album_identity(entry := entries.get(path)) is not None
    }
    inherited_albums = {identity[:2] for identity in inherited_identities}
    # Resolving a cover path asks the filesystem (often a network drive) once per path component.
    # Only files of the edited albums can match, so only they are resolved, once per distinct path.
    return {
        path: {**entry, "cover_inherited_from_structural_edit": True}
        for path in candidate_paths
        if album_identity(entry := file_cache.get(path)) in inherited_albums
        and cover_identity(entry) in inherited_identities
    }


def _normalize_empty_exception_rebase_entries(
    file_cache: dict[str, JsonDict],
    *,
    paths: set[str] | None = None,
) -> dict[str, JsonDict]:
    normalized_file_cache = dict(file_cache)
    normalized_paths = set(file_cache) if paths is None else paths
    for path in normalized_paths:
        entry = file_cache.get(path)
        if not isinstance(entry, dict):
            continue
        normalized_entry = dict(entry)
        if (
            "exception_type" in normalized_entry
            and not normalize_exception_value(normalized_entry["exception_type"])
        ):
            normalized_entry["exception_type"] = ""
        normalized_file_cache[path] = normalized_entry
    return normalized_file_cache


def save_task_result(task_id: str) -> JsonDict:
    with _SAVE_TASKS_LOCK:
        result = dict(_SAVE_TASKS.get(task_id, {}))
    return {key: value for key, value in result.items() if not key.startswith("_")}


def bind_save_task_projection(
    task_id: str,
    *,
    account_id: int,
    library_id: int,
    path_refs: dict[str, str],
) -> None:
    update_save_task(
        task_id,
        _projection_context={
            "account_id": account_id,
            "library_id": library_id,
            "path_refs": dict(path_refs),
        },
    )


def save_task_projection_context(task_id: str) -> JsonDict | None:
    with _SAVE_TASKS_LOCK:
        context = _SAVE_TASKS.get(task_id, {}).get("_projection_context")
        if not isinstance(context, dict):
            return None
        return {
            **context,
            "path_refs": dict(context.get("path_refs") or {}),
        }


def latest_structural_tag_edit_destination(
    resource_keys: set[str] | frozenset[str],
    *,
    completed_after_monotonic: float,
) -> JsonDict | None:
    requested_keys = frozenset(
        str(key or "").strip()
        for key in resource_keys
        if str(key or "").strip()
    )
    if not requested_keys:
        return None
    with _SAVE_TASKS_LOCK:
        candidates = [
            task
            for task in _SAVE_TASKS.values()
            if task.get("status") == "completed"
            and float(task.get("_structural_completed_monotonic") or 0.0)
            >= completed_after_monotonic
            and requested_keys.issubset(
                frozenset(task.get("_structural_resource_keys") or ())
            )
            and int(task.get("destination_album_id") or 0) > 0
        ]
        if not candidates:
            return None
        latest = max(
            candidates,
            key=lambda task: float(task.get("_structural_completed_monotonic") or 0.0),
        )
        return {
            "destination_album_id": int(latest["destination_album_id"]),
            "destination_album_key": str(latest.get("destination_album_key") or ""),
            "destination_artist": str(latest.get("destination_artist") or ""),
        }


def save_task_timing_recorder(task_id: str) -> EditTagTimingRecorder | None:
    with _SAVE_TASKS_LOCK:
        recorder = _SAVE_TASKS.get(task_id, {}).get("_timing_recorder")
    return recorder if isinstance(recorder, EditTagTimingRecorder) else None


def update_save_task(task_id: str, **changes) -> None:
    with _SAVE_TASKS_LOCK:
        task = _SAVE_TASKS.setdefault(task_id, {"id": task_id, "status": "pending"})
        task.update(changes)


def create_save_task(kind: str) -> str:
    task_id = uuid.uuid4().hex
    update_save_task(task_id, kind=kind, status="pending", created_at=datetime.now(timezone.utc).isoformat())
    return task_id


def _build_save_failure_log_entry(
    log_entry: JsonDict,
    error: object,
    changed_paths: set[str],
) -> JsonDict:
    files = sorted(
        {
            str(path or "")
            for path in [*(log_entry.get("files") or []), *changed_paths]
            if str(path or "")
        }
    )
    return {
        **log_entry,
        "id": uuid.uuid4().hex,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "action": "Tag edit failed",
        "file_count": len(files),
        "files": files,
        "error": str(error),
    }


# Owner (2026-11-23, approved through 6.5): a save whose files are written but whose album re-read failed.
CATCH_UP_PENDING_MESSAGE = "Tags saved. The library will catch up shortly."
# Queues the library's catch-up with a verified save; the callback gets "settled" or "failed".
VerifiedSaveCatchUp = Callable[..., object]


def _catch_up_verified_save(
    task_id: str,
    *,
    catch_up: VerifiedSaveCatchUp,
    config: dict[str, object],
    logger: object,
    append_log_history: LogHistoryAppender,
    log_app_event: AppEventLogger,
    log_entry: JsonDict,
    error: object,
) -> None:
    """Owner's rule (2026-11-23): the save's files are written and verified, so it has succeeded. Its DB step
    failed: nothing is restored, the task is "finishing" and the library re-reads only this save's files."""
    recorded = Event()

    def settle(outcome: str) -> None:
        if outcome == "settled":
            if not recorded.is_set():
                recorded.set()
                try:
                    append_log_history(config, log_entry)
                except Exception:
                    logger.exception("Could not record a caught-up tag edit in History.")
            update_save_task(task_id, status="completed", requires_view_refresh=True, warnings=[],
                             completed_at=datetime.now(timezone.utc).isoformat())
        elif save_task_result(task_id).get("status") == "finishing":
            # The first failed re-read answers the page; later retries continue in the background.
            update_save_task(task_id, status="completed", requires_view_refresh=False,
                             warnings=[CATCH_UP_PENDING_MESSAGE], catch_up_pending=True,
                             completed_at=datetime.now(timezone.utc).isoformat())

    try:
        log_app_event(config, logger, "Tag edit saved; the library is catching up", level="warning",
                      error=str(error), **{key: value for key, value in log_entry.items()
                                           if key not in {"id", "timestamp", "action"}})
    except Exception:
        pass
    update_save_task(task_id, status="finishing")
    catch_up(on_settled=settle)


def _fail_save_task(
    task_id: str,
    *,
    config: dict[str, object],
    logger: object,
    append_log_history: LogHistoryAppender,
    log_app_event: AppEventLogger,
    log_entry: JsonDict,
    changed_paths: set[str],
    error: object,
    compensation_succeeded: bool,
) -> None:
    failure_entry = _build_save_failure_log_entry(log_entry, error, changed_paths)
    try:
        append_log_history(config, failure_entry)
    except Exception:
        pass
    try:
        log_app_event(
            config,
            logger,
            "Tag edit failed",
            level="error",
            **{
                key: value
                for key, value in failure_entry.items()
                if key not in {"id", "timestamp", "action"}
            },
        )
    except Exception:
        pass
    update_save_task(
        task_id,
        status="failed",
        completed_at=datetime.now(timezone.utc).isoformat(),
        error=str(error),
        log_entry=failure_entry,
        failure_stage="persistence",
        edit_outcome=(
            "failed_rolled_back" if compensation_succeeded else "recovery_pending"
        ),
    )


def _post_commit_value(
    warnings: list[str],
    stage: str,
    callback: Callable[[], object],
    default: object,
) -> object:
    try:
        return callback()
    except Exception as exc:
        warnings.append(
            f"{stage} failed after persistence committed: {exc}"
        )
        return default


def _committed_values_from_cache_changes(
    *,
    previous_file_cache: dict[str, JsonDict],
    updated_file_cache: dict[str, JsonDict],
    changed_paths: set[str],
    changed_field_names: set[str],
) -> dict[str, JsonDict]:
    committed: dict[str, JsonDict] = {}
    for path in sorted(changed_paths):
        previous_entry = previous_file_cache.get(path)
        updated_entry = updated_file_cache.get(path)
        if not isinstance(updated_entry, dict):
            continue
        previous_entry = previous_entry if isinstance(previous_entry, dict) else {}
        fields = {
            field: updated_entry.get(field, "")
            for field in changed_field_names
            if updated_entry.get(field, "") != previous_entry.get(field, "")
        }
        if fields:
            committed[path] = fields
    return committed


def _finalize_save_task(
    task_id: str,
    *,
    config: dict[str, object],
    logger: object,
    get_state: StateProvider,
    rebuild_affected_albums_in_state: AlbumStateRebuilder,
    build_relation_views: RelationViewBuilder,
    schedule_cache_updates_save: CacheSaveScheduler,
    append_log_history: LogHistoryAppender,
    log_app_event: AppEventLogger,
    find_albums_by_track_paths: AlbumFinder,
    find_problematic_album_by_track_paths: ProblematicAlbumFinder,
    updated_file_cache: dict[str, JsonDict],
    previous_file_cache: dict[str, JsonDict],
    changed_paths: set[str],
    requested_track_paths: set[str],
    separate_release_keys: set[str],
    changed_field_names: set[str],
    structural_edit_fields: set[str],
    log_entry: JsonDict,
    relation_projection_edit_fields: set[str] | None = None,
    scoped_postgres_exception_only: bool = False,
    run_state_mutation: StateMutationGuard | None = None,
    compensate_save_task: StructuralTagEditCompensator | None = None,
    catch_up_verified_save: VerifiedSaveCatchUp | None = None,
    before_persistence_commit: Callable[[object], object] | None = None,
    complete_scoped_persistence: Callable[[], object] | None = None,
    record_scoped_persistence_failure: ScopedPersistenceFailureRecorder | None = None,
    timing_recorder: EditTagTimingRecorder | None = None,
) -> None:
    finalize_started = perf_counter()
    persistence_started = finalize_started
    changed_entries = {
        path: dict(updated_file_cache[path])
        for path in changed_paths
        if isinstance(updated_file_cache.get(path), dict)
    }
    operation_baseline = {
        path: dict(previous_file_cache[path])
        for path in changed_paths
        if isinstance(previous_file_cache.get(path), dict)
    }
    committed_relation_state: dict[str, object] | None = None
    durable_boundary_crossed = False
    try:
        if scoped_postgres_exception_only:
            if complete_scoped_persistence is not None:
                complete_scoped_persistence()
            durable_boundary_crossed = True
        else:
            _rebase_non_cover_cache_entry_changes(
                baseline_file_cache=operation_baseline,
                changed_entries=changed_entries,
                latest_file_cache=_live_file_cache_entries(
                    get_state().get("file_cache") or {},
                    operation_baseline,
                    changed_paths,
                ),
            )
            persistence_options = (
                {"before_commit": before_persistence_commit}
                if before_persistence_commit is not None
                else {}
            )
            persistence_future = schedule_cache_updates_save(
                changed_entries,
                operation_baseline,
                **persistence_options,
            )
            if persistence_future is not None:
                durable_result = persistence_future.result()
                durable_boundary_crossed = True
                if isinstance(durable_result, dict):
                    committed_relation_state = durable_result
            elif before_persistence_commit is not None:
                raise RuntimeError(
                    "Tag edit persistence returned no durable completion task."
                )
    except Exception as exc:
        if catch_up_verified_save is not None and not scoped_postgres_exception_only:
            _catch_up_verified_save(
                task_id, catch_up=catch_up_verified_save, config=config, logger=logger,
                append_log_history=append_log_history, log_app_event=log_app_event, log_entry=log_entry, error=exc,
            )
            return
        compensation_succeeded = False
        try:
            if compensate_save_task is not None:
                compensate_save_task(
                    changed_paths=set(changed_paths),
                    previous_file_entries=previous_file_cache,
                    updated_file_entries=updated_file_cache,
                    changed_field_names=set(changed_field_names),
                )
                compensation_succeeded = True
        except Exception as compensation_exc:
            compensation_succeeded = False
            exc = compensation_exc
        if record_scoped_persistence_failure is not None:
            try:
                record_scoped_persistence_failure(compensation_succeeded, exc)
            except Exception as journal_exc:
                logger.exception(
                    "Could not record tag edit compensation outcome: %s",
                    journal_exc,
                )
        _fail_save_task(
            task_id,
            config=config,
            logger=logger,
            append_log_history=append_log_history,
            log_app_event=log_app_event,
            log_entry=log_entry,
            changed_paths=set(changed_paths),
            error=exc,
            compensation_succeeded=compensation_succeeded,
        )
        return
    persistence_ms = (perf_counter() - persistence_started) * 1000.0

    warnings: list[str] = []

    def record_runtime_failure(stage: str, exc: Exception) -> None:
        if not durable_boundary_crossed:
            raise exc
        warnings.append(f"{stage} failed after persistence committed: {exc}")

    def refresh_runtime_state() -> None:
        st = get_state()
        rebase_baseline = operation_baseline
        rebase_changes = changed_entries
        rebase_latest = _live_file_cache_entries(
            st.get("file_cache") or {},
            operation_baseline,
            changed_paths,
        )
        if scoped_postgres_exception_only:
            rebase_baseline = _normalize_empty_exception_rebase_entries(
                operation_baseline
            )
            rebase_changes = _normalize_empty_exception_rebase_entries(
                changed_entries
            )
            rebase_latest = _normalize_empty_exception_rebase_entries(
                rebase_latest,
                paths=set(changed_entries),
            )
        current_file_cache = merge_file_cache_entries(
            st,
            _rebase_non_cover_cache_entry_changes(
                baseline_file_cache=rebase_baseline,
                changed_entries=rebase_changes,
                latest_file_cache=rebase_latest,
            ),
        )
        if not scoped_postgres_exception_only:
            try:
                rebuild_affected_albums_in_state(
                    st,
                    previous_file_cache,
                    current_file_cache,
                    changed_paths or requested_track_paths,
                    separate_release_keys,
                )
            except Exception as exc:
                record_runtime_failure("Album state rebuild", exc)
        relation_projection_fields = (
            relation_projection_edit_fields
            if relation_projection_edit_fields is not None
            else {"artist", "album_artist"}
        )
        if (
            changed_field_names & relation_projection_fields
            and not scoped_postgres_exception_only
            and (
                not isinstance(committed_relation_state, dict)
                or (
                    committed_relation_state.get("projection_mode") != "stale"
                    # Deferred to the journal: background work, not a failure.
                    and not committed_relation_state.get("relation_publication_deferred")
                )
            )
        ):
            try:
                if isinstance(committed_relation_state, dict):
                    from music_app.services.scoped_relation_projection import apply_committed_relation_state
                    apply_committed_relation_state(st, committed_relation_state, config=config)
                else:
                    raise RuntimeError(
                        "Postgres persistence returned no canonical relation projection state."
                    )
            except Exception as exc:
                record_runtime_failure("Relation state refresh", exc)

        from music_app.services.problematic_albums import invalidate_problematic_albums_payload_cache
        from music_app.services.utility_rules import invalidate_utility_rules_payload_cache
        from music_app.services.library_browse_postgres import refresh_postgres_utility_projections_after_edit

        # The Postgres list is patched for the edited files, never dropped whole.
        for stage, callback in (
            (
                "Problematic album invalidation",
                lambda: invalidate_problematic_albums_payload_cache(st, include_postgres=False),
            ),
            (
                "Utility rule invalidation",
                lambda: invalidate_utility_rules_payload_cache(st, include_postgres=False),
            ),
            (
                "Utility projection refresh",
                lambda: refresh_postgres_utility_projections_after_edit(
                    config, track_paths=changed_paths or requested_track_paths,
                    previous_entries=[
                        entry for path in (changed_paths or requested_track_paths)
                        if isinstance(entry := previous_file_cache.get(path), dict)
                    ],
                ),
            ),
        ):
            try:
                callback()
            except Exception as exc:
                record_runtime_failure(stage, exc)

    state_guard = run_state_mutation or (lambda action: action())
    try:
        state_guard(refresh_runtime_state)
    except Exception as exc:
        if durable_boundary_crossed:
            warnings.append(
                f"Runtime state refresh failed after persistence committed: {exc}"
            )
        else:
            update_save_task(
                task_id,
                status="failed",
                completed_at=datetime.now(timezone.utc).isoformat(),
                error=str(exc),
            )
            return
    _post_commit_value(
        warnings,
        "History update",
        lambda: append_log_history(config, log_entry),
        None,
    )
    _post_commit_value(
        warnings,
        "Application event log",
        lambda: log_app_event(
            config,
            logger,
            str(log_entry.get("action") or "Library save completed"),
            level="info",
            **{
                key: value
                for key, value in log_entry.items()
                if key not in {"id", "timestamp", "action"}
            },
        ),
        None,
    )
    updated_albums = _post_commit_value(
        warnings,
        "Album refresh",
        lambda: find_albums_by_track_paths(requested_track_paths),
        [],
    )
    updated_problematic_album = _post_commit_value(
        warnings,
        "Problematic album refresh",
        lambda: find_problematic_album_by_track_paths(requested_track_paths),
        None,
    )
    completion = {
        "status": "completed",
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "updated_albums": updated_albums,
        "updated_problematic_album": updated_problematic_album,
        "requires_view_refresh": bool(
            changed_field_names & structural_edit_fields
        )
        or bool(warnings),
        "log_entry": log_entry,
        "committed_values": _committed_values_from_cache_changes(
            previous_file_cache=previous_file_cache,
            updated_file_cache=updated_file_cache,
            changed_paths=changed_paths,
            changed_field_names=changed_field_names,
        ),
        "timings": {
            "postgres_ms": round(persistence_ms, 3),
            "finalization_ms": round(
                (perf_counter() - finalize_started) * 1000.0,
                3,
            ),
        },
    }
    if warnings:
        completion["warnings"] = warnings
    if timing_recorder is not None:
        completion.update(timing_recorder.snapshot())
        completion["_timing_recorder"] = timing_recorder
    update_save_task(task_id, **completion)


def finalize_save_task(
    task_id: str,
    *args,
    structural_tag_edit_reservation: object | None = None,
    **kwargs,
) -> None:
    try:
        _finalize_save_task(task_id, *args, **kwargs)
    finally:
        release = getattr(structural_tag_edit_reservation, "release", None)
        if callable(release):
            release()


def finalize_structural_tag_edit_save_task(
    task_id: str,
    *,
    config: dict[str, object],
    logger: object,
    get_state: StateProvider,
    rebuild_affected_albums_in_state: AlbumStateRebuilder,
    persist_structural_tag_edit: StructuralTagEditPersister,
    catch_up_verified_save: VerifiedSaveCatchUp | None = None,
    append_log_history: LogHistoryAppender,
    log_app_event: AppEventLogger,
    find_albums_by_track_paths: AlbumFinder,
    find_problematic_album_by_track_paths: ProblematicAlbumFinder,
    updated_file_cache: dict[str, JsonDict],
    previous_file_cache: dict[str, JsonDict],
    changed_paths: set[str],
    requested_track_paths: set[str],
    separate_release_keys: set[str],
    changed_field_names: set[str],
    structural_edit_fields: set[str],
    log_entry: JsonDict,
    relation_projection_edit_fields: set[str] | None = None,
    schedule_relation_projection_rebuild: Callable[[str], object] | None = None,
    run_state_mutation: StateMutationGuard | None = None,
    structural_tag_edit_reservation: object | None = None,
    before_persistence_commit: Callable[[object], object] | None = None,
    record_scoped_persistence_failure: ScopedPersistenceFailureRecorder | None = None,
    timing_recorder: EditTagTimingRecorder | None = None,
    lock_wait_seconds: float | None = None,
) -> None:
    """``lock_wait_seconds`` bounds the save's wait for the inventory lock. Past it the save raises
    EditSaveLockBusy with its files written and intent stored, keeping its reservation for the
    background completion (row B2); None waits as long as the publication takes."""
    from music_app.services.scan_cache_persistence import EditSaveLockBusy, edit_save_lock_wait

    finalize_started = perf_counter()
    finishing = False
    try:
        try:
            persistence_started = perf_counter()
            persistence_options = (
                {"before_commit": before_persistence_commit}
                if before_persistence_commit is not None
                else {}
            )
            with (
                timing_recorder.measure("postgres_commit")
                if timing_recorder is not None
                else nullcontext()
            ), collect_persistence_stages() as persistence_stages, edit_save_lock_wait(lock_wait_seconds):
                try:
                    persistence_result = persist_structural_tag_edit(
                        changed_paths=set(changed_paths),
                        previous_file_entries=previous_file_cache,
                        updated_file_entries=updated_file_cache,
                        changed_field_names=set(changed_field_names),
                        # Read on this background thread, and only by a blank-Album edit.
                        blank_album_evidence=lambda paths: album_container_sibling_entries(get_state(), paths),
                        **persistence_options,
                    )
                finally:
                    if timing_recorder is not None:
                        timing_recorder.record_postgres_commit_stages(persistence_stages)
            persistence_ms = (perf_counter() - persistence_started) * 1000.0
        except EditSaveLockBusy:
            # Saved, finishing: never compensate (restore) written files for a busy lock.
            finishing = True
            raise
        except Exception as exc:
            if catch_up_verified_save is not None:
                _catch_up_verified_save(
                    task_id, catch_up=catch_up_verified_save, config=config, logger=logger,
                    append_log_history=append_log_history, log_app_event=log_app_event, log_entry=log_entry,
                    error=exc,
                )
                return
            # Without a stored intent there is nothing to catch up from; the files keep their new tags.
            compensation_succeeded = False
            if record_scoped_persistence_failure is not None:
                try:
                    record_scoped_persistence_failure(compensation_succeeded, exc)
                except Exception as journal_exc:
                    logger.exception(
                        "Could not record structural tag edit compensation outcome: %s",
                        journal_exc,
                    )
            _fail_save_task(
                task_id,
                config=config,
                logger=logger,
                append_log_history=append_log_history,
                log_app_event=log_app_event,
                log_entry=log_entry,
                changed_paths=set(changed_paths),
                error=exc,
                compensation_succeeded=compensation_succeeded,
            )
            return

        warnings: list[str] = []
        if (
            persistence_result.get("projection_mode") == "stale"
            and schedule_relation_projection_rebuild is not None
        ):
            rebuild_reason = str(
                persistence_result.get("rebuild_reason")
                or "structural_tag_edit_requires_full_projection"
            )
            _post_commit_value(
                warnings,
                "Relation projection rebuild scheduling",
                lambda: schedule_relation_projection_rebuild(rebuild_reason),
                None,
            )
        committed_separate_release_key = str(
            persistence_result.get("separate_release_key") or ""
        ).strip()
        committed_separate_release_keys = {
            str(key) for key in persistence_result.get("separate_release_keys", []) if key
        }
        committed_relation_views = persistence_result.get("relation_views")

        def refresh_runtime_state() -> None:
            st = get_state()
            st["inventory_mutation_revision"] = max(
                int(st.get("inventory_mutation_revision") or 0),
                int(persistence_result.get("inventory_mutation_revision") or 0),
            )
            current_separate_release_keys = set(separate_release_keys)
            current_separate_release_keys.update(committed_separate_release_keys)
            if committed_separate_release_key:
                current_separate_release_keys.add(
                    committed_separate_release_key
                )
            st["separate_release_keys"] = current_separate_release_keys
            operation_baseline = {
                path: dict(previous_file_cache[path])
                for path in changed_paths
                if isinstance(previous_file_cache.get(path), dict)
            }
            changed_entries = {
                path: dict(updated_file_cache[path])
                for path in changed_paths
                if isinstance(updated_file_cache.get(path), dict)
            }
            current_file_cache = merge_file_cache_entries(
                st,
                _rebase_committed_structural_entry_changes(
                    baseline_file_cache=operation_baseline,
                    changed_entries=changed_entries,
                    latest_file_cache=_live_file_cache_entries(
                        st.get("file_cache") or {},
                        operation_baseline,
                        changed_paths,
                    ),
                ),
            )
            inherited_paths = set(persistence_result.get("cover_inherited_paths", [])) & set(changed_paths)
            if persistence_result.get("cover_inherited_from_structural_edit") is True:
                inherited_paths.update(changed_paths)
            if inherited_paths:
                current_file_cache = merge_file_cache_entries(
                    st,
                    _structurally_inherited_cover_entries(
                        file_cache=current_file_cache,
                        # The albums the tracks left and joined, before they
                        # are rebuilt below.
                        candidate_paths=affected_album_track_paths(
                            st,
                            previous_file_cache,
                            current_file_cache,
                            inherited_paths,
                            current_separate_release_keys,
                        ),
                        previous_file_entries=previous_file_cache,
                        updated_file_entries=updated_file_cache,
                        changed_paths=inherited_paths,
                    ),
                )
            required_relation_fields = (
                structural_edit_fields | {"artist"}
                if relation_projection_edit_fields is None
                else relation_projection_edit_fields
            )
            # A publication deferred to the journal is background work (its owner replays the albums), not a
            # failure: the save completes with the normal message.
            if (changed_field_names & required_relation_fields
                    and not persistence_result.get("relation_publication_deferred")):
                if (
                    not isinstance(committed_relation_views, dict)
                    and not isinstance(persistence_result.get('relation_view_patch'), dict)
                    and persistence_result.get("projection_mode") != "stale"
                ):
                    warnings.append(
                        "Relation state refresh failed after persistence committed: "
                        "Postgres persistence returned no canonical relation projection state."
                    )
                elif isinstance(committed_relation_views, dict) or isinstance(persistence_result.get('relation_view_patch'), dict):
                    from music_app.services.scoped_relation_projection import apply_committed_relation_state
                    apply_committed_relation_state(st, persistence_result, config=config)
            try:
                rebuild_affected_albums_in_state(
                    st,
                    previous_file_cache,
                    current_file_cache,
                    changed_paths or requested_track_paths,
                    current_separate_release_keys,
                )
            except Exception as exc:
                warnings.append(
                    f"Album state rebuild failed after persistence committed: {exc}"
                )
            from music_app.services.problematic_albums import invalidate_problematic_albums_payload_cache
            from music_app.services.utility_rules import invalidate_utility_rules_payload_cache

            # Structural persistence already patched the Postgres utility projections.
            for stage, callback in (
                (
                    "Problematic album invalidation",
                    lambda: invalidate_problematic_albums_payload_cache(st, include_postgres=False),
                ),
                (
                    "Utility rule invalidation",
                    lambda: invalidate_utility_rules_payload_cache(st, include_postgres=False),
                ),
            ):
                try:
                    callback()
                except Exception as exc:
                    warnings.append(
                        f"{stage} failed after persistence committed: {exc}"
                    )

        state_guard = run_state_mutation or (lambda action: action())
        with (
            timing_recorder.measure("runtime_reconciliation")
            if timing_recorder is not None
            else nullcontext()
        ):
            _post_commit_value(
                warnings,
                "Runtime state refresh",
                lambda: state_guard(refresh_runtime_state),
                None,
            )
        warning_count_before_canonical_lookup = len(warnings)
        canonical_lookup_paths = set(requested_track_paths) | {
            str(path) for path in persistence_result.get("affected_track_paths", []) if path
        }
        with (
            timing_recorder.measure("canonical_album_lookup")
            if timing_recorder is not None
            else nullcontext()
        ):
            updated_albums = _post_commit_value(
                warnings,
                "Canonical album reconciliation",
                lambda: find_albums_by_track_paths(canonical_lookup_paths),
                [],
            )
        reconciliation_pending = (
            len(warnings) > warning_count_before_canonical_lookup
        )
        with (
            timing_recorder.measure("history_publication")
            if timing_recorder is not None
            else nullcontext()
        ):
            _post_commit_value(
                warnings,
                "History update",
                lambda: append_log_history(config, log_entry),
                None,
            )
        with (
            timing_recorder.measure("event_publication")
            if timing_recorder is not None
            else nullcontext()
        ):
            _post_commit_value(
                warnings,
                "Application event log",
                lambda: log_app_event(
                    config,
                    logger,
                    str(log_entry.get("action") or "Library save completed"),
                    level="info",
                    **{
                        key: value
                        for key, value in log_entry.items()
                        if key not in {"id", "timestamp", "action"}
                    },
                ),
                None,
            )
        with (
            timing_recorder.measure("problematic_album_lookup")
            if timing_recorder is not None
            else nullcontext()
        ):
            updated_problematic_album = _post_commit_value(
                warnings,
                "Problematic album refresh",
                lambda: find_problematic_album_by_track_paths(requested_track_paths),
                None,
            )
        completion = {
            "status": "completed",
            "completed_at": datetime.now(timezone.utc).isoformat(),
            "updated_albums": updated_albums,
            "updated_problematic_album": updated_problematic_album,
            "reconciliation_pending": reconciliation_pending,
            "destination_album_id": persistence_result.get("destination_album_id"),
            "destination_album_key": persistence_result.get("destination_album_key"),
            "destination_artist": persistence_result.get("destination_artist_name"),
            "inventory_mutation_revision": persistence_result.get(
                "inventory_mutation_revision"
            ),
            "orphaned_source_artists": list(
                persistence_result.get("orphaned_source_artists") or []
            ),
            # Albums the save emptied (joined into another): open pages drop their cards.
            "retired_album_keys": list(persistence_result.get("retired_album_keys") or []),
            "requires_view_refresh": bool(
                changed_field_names & structural_edit_fields
            )
            or bool(warnings),
            "log_entry": log_entry,
            "committed_values": _committed_values_from_cache_changes(
                previous_file_cache=previous_file_cache,
                updated_file_cache=updated_file_cache,
                changed_paths=changed_paths,
                changed_field_names=changed_field_names,
            ),
            "timings": {
                "postgres_ms": round(persistence_ms, 3),
                "finalization_ms": round(
                    (perf_counter() - finalize_started) * 1000.0,
                    3,
                ),
            },
        }
        if warnings:
            completion["warnings"] = warnings
        if timing_recorder is not None:
            completion.update(timing_recorder.snapshot())
            completion["_timing_recorder"] = timing_recorder
        reservation_resource_keys = frozenset(
            getattr(structural_tag_edit_reservation, "_resource_keys", ()) or ()
        )
        if reservation_resource_keys:
            completion["_structural_resource_keys"] = reservation_resource_keys
            completion["_structural_completed_monotonic"] = perf_counter()
        update_save_task(task_id, **completion)
        log_info = getattr(logger, "info", None)
        if timing_recorder is not None and callable(log_info):
            snapshot = timing_recorder.snapshot()
            log_info(
                "Edit Tags save timings files=%d phases=%s postgres_commit_stages=%s",
                len(changed_paths), snapshot["phase_timings_ms"],
                snapshot["postgres_commit_stages_ms"],
            )
    finally:
        release = getattr(structural_tag_edit_reservation, "release", None)
        if callable(release) and not finishing:
            release()


def _release_cancelled_save_reservation(future, reservation) -> None:
    if future.cancelled():
        release = getattr(reservation, "release", None)
        if callable(release):
            release()


def queue_finalize_save_task(*, wait_for_completion: bool = False, **kwargs) -> None:
    if wait_for_completion:
        finalize_save_task(**kwargs)
        return
    try:
        future = _SAVE_TASK_EXECUTOR.submit(finalize_save_task, **kwargs)
        future.add_done_callback(
            lambda completed: _release_cancelled_save_reservation(
                completed, kwargs.get("structural_tag_edit_reservation"),
            )
        )
    except Exception:
        release = getattr(
            kwargs.get("structural_tag_edit_reservation"),
            "release",
            None,
        )
        if callable(release):
            release()
        raise


def queue_finalize_structural_tag_edit_save_task(
    *,
    wait_for_completion: bool = False,
    **kwargs,
) -> None:
    if wait_for_completion:
        from music_app.services.scan_cache_persistence import EditSaveLockBusy, edit_save_lock_wait_seconds

        try:
            finalize_structural_tag_edit_save_task(
                **kwargs, lock_wait_seconds=edit_save_lock_wait_seconds(kwargs.get("config")))
        except EditSaveLockBusy:
            # The request answers "saved, finishing"; the same finalize completes the stored intent in
            # the background as soon as the lock frees, holding the save's reservation until then.
            update_save_task(kwargs["task_id"], status="finishing")
            _submit_structural_finalize(kwargs)
        return
    _submit_structural_finalize(kwargs)


def _submit_structural_finalize(kwargs: dict) -> None:
    try:
        future = _STRUCTURAL_TAG_EDIT_EXECUTOR.submit(
            finalize_structural_tag_edit_save_task,
            **kwargs,
        )
        future.add_done_callback(
            lambda completed: _release_cancelled_save_reservation(
                completed, kwargs.get("structural_tag_edit_reservation"),
            )
        )
    except Exception:
        release = getattr(
            kwargs.get("structural_tag_edit_reservation"),
            "release",
            None,
        )
        if callable(release):
            release()
        raise
