from __future__ import annotations

import contextvars
import logging
import os
import uuid
from collections.abc import Callable, Mapping
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import nullcontext
from pathlib import Path

from music_app.services.app_logging import flush_log_handlers, flush_log_handlers_debounced
# Cover jobs log per job and per candidate: application log only, never a
# log-history write (one database connection each).
from music_app.services.app_logging import log_app_message_event as log_job_event
from music_app.services.album_cover_candidate_publisher import AlbumCoverCandidatePublisher
from music_app.services.album_cover_candidate_snapshots_postgres import (
    AlbumCoverCandidateSnapshotRepository,
)
from music_app.services.cache import run_cover_mutation_for_config
from music_app.services.cover_workflow import (
    begin_prepared_remote_cover_promotion,
    cover_promotion_effect,
    cover_revision_for_path,
)
from music_app.services.cover_mutation import CoverMutationEffect, CoverMutationFinalizationError, CoverMutationCommitUncertainError
from music_app.services.covers import find_cover_image, images_are_visually_similar
from music_app.services import cover_refresh_provider
from music_app.services.cover_refresh_runtime import record_cover_change
from music_app.services.cover_provider_candidates import (
    CoverCandidate,
    cover_candidate_to_lookup_match,
)
from music_app.services.cover_provider_outcomes_postgres import persist_cover_provider_outcomes
from music_app.services.edit_state import rebuild_affected_albums_in_state
from music_app.services.library import build_albums_from_file_cache
from music_app.services.scan_cache_persistence import select_scan_cache_adapter
from music_app.services.ordered_cover_references import OrderedCoverSelectionConflict
from music_app.services.library_album_index import publish_library_albums
from music_app.services.library_roots import configured_library_root_paths_snapshot, library_category_label
from music_app.services.scan_cache_persistence import CoverSelectionWithoutAlbum, shared_scan_cache_connection
from music_app.services.user_cover_choice import write_back_sequence, written_back_since

StateGetter = Callable[[], dict[str, object]]


class _CoverRefreshSuperseded(RuntimeError):
    """A prepared background write no longer owns the runtime generation."""


_SLOW_COVER_FETCH_LOG_THRESHOLD_MS = 8000
_LOGGER = logging.getLogger(__name__)

_COVER_SELECTION_FIELDS = (
    "cover_path", "cover_revision", "cover_selection_origin", "remote_cover_url",
    "cover_selection_provenance",
    "local_cover_width", "local_cover_height",
    "remote_cover_thumbnail_url", "remote_cover_source", "remote_cover_source_label",
    "remote_cover_album_url", "remote_cover_width", "remote_cover_height",
)


def _cover_selection_values(entry: Mapping[str, object]) -> tuple[object, ...]:
    return tuple(entry.get(field) for field in _COVER_SELECTION_FIELDS)


_SELECTED_COVER_FILE_MISSING_MESSAGE = "Cover file missing; saved choice kept."


def _library_root_unavailable_message(label: str | None) -> str:
    where = f"{label} is offline" if label else "This album's drive or share is offline"
    return f"{where}, so this album was skipped. Its saved cover was not changed."


def _unreachable_album_roots(
    config, jobs: list[dict[str, object]], file_cache: Mapping[str, object],
) -> dict[int, str | None]:
    """Maps each job whose library root cannot be reached to that root's
    label (None when its tracks name no single root). The probe is the
    configured root holding the album folder, else the folder's drive or
    share. Each is probed once per run, before any search; an offline one
    reads as missing, so none of its albums may be searched or changed."""
    try:
        roots = configured_library_root_paths_snapshot(config) if config else ()
    except Exception as exc:
        _LOGGER.warning("Library roots unavailable for the cover reachability probe error=%r", exc)
        roots = ()

    def probe_for(folder: Path) -> str:
        holding = [root for root in roots if folder.is_relative_to(root)]
        return str(max(holding, key=lambda root: len(root.parts))) if holding else folder.anchor

    probes = {id(job): probe_for(Path(str(job["folder"]))) for job in jobs}
    reachable = {probe: os.path.isdir(probe) for probe in set(probes.values()) if probe}
    unreachable: dict[int, str | None] = {}
    for job in jobs:
        probe = probes[id(job)]
        if not probe or reachable[probe]:
            continue
        categories = {
            entry["library_root_category"] for path in job.get("track_paths") or []
            if isinstance(entry := file_cache.get(str(path)), dict) and entry.get("library_root_category")
        }
        unreachable[id(job)] = library_category_label(categories.pop()) if len(categories) == 1 else None
    return unreachable


def _cover_run_summary(job_results: list[dict[str, object]]) -> str:
    offline = [item for item in job_results if item.get("reason") == "library_root_unavailable"]
    missing = sum(item.get("reason") == "selected_cover_file_missing" for item in job_results)
    parts: list[str] = []
    if offline:
        labels = sorted({str(item["library_root_label"]) for item in offline if item.get("library_root_label")})
        if any(not item.get("library_root_label") for item in offline):
            labels.append("a library drive or share")
        where = f"{' and '.join(labels)} {'is' if len(labels) == 1 else 'are'} offline"
        parts.append(
            f"Cover search skipped: {where}. Saved covers were not changed."
            if len(offline) == len(job_results)
            else f"{len(offline)} album(s) skipped because {where}; their saved covers were not changed."
        )
    if missing:
        parts.append(f"{missing} album(s) have a missing cover file; saved choice kept.")
    return " ".join(parts)


def _recover_existing_cover_selection(
    *, config, job, cover_path, file_cache, get_state, library_state,
    cache_lock, scan_generation, cover_generation,
    expected_inventory_mutation_revision=None,
) -> tuple[bool, bool]:
    """Commit recovered artwork before publishing its cover fields to runtime."""
    folder = Path(job["folder"]).resolve()
    selected = cover_path.resolve()
    paths = {str(path) for path in job.get("track_paths") or []}
    entries = {path: file_cache[path] for path in paths if isinstance(file_cache.get(path), dict)}
    if str(job.get("cover_selection_origin") or "").strip().casefold() == "user":
        return False, False
    if any(str(entry.get("cover_selection_origin") or "").strip().casefold() == "user" for entry in entries.values()):
        return False, False
    if not paths or len(entries) != len(paths):
        return False, True
    album_ids = {
        entry["album_id"] for entry in entries.values()
        if type(entry.get("album_id")) is int and entry["album_id"] > 0
    }
    if len(album_ids) > 1:
        return False, True
    if not selected.is_relative_to(folder) or not selected.is_file():
        return False, True
    if any(not Path(path).resolve().is_relative_to(folder) for path in paths):
        return False, True

    baseline = {path: _cover_selection_values(entry) for path, entry in entries.items()}
    expected_states = {
        (str(entry.get("cover_selection_origin") or "").strip().casefold(),
         str(entry.get("cover_revision") or ""))
        for entry in entries.values()
    }
    if len(expected_states) != 1:
        return False, True
    expected_origin, expected_revision = next(iter(expected_states))

    def state_is_current() -> bool:
        current = get_state()
        if current is not library_state:
            return False
        if cover_generation is not None and int(current.get("cover_generation") or 0) != cover_generation:
            return False
        if scan_generation is not None:
            if current.get("scan_in_progress") or int(current.get("scan_generation") or 0) != scan_generation:
                return False
        current_entries = current.get("file_cache") or {}
        return all(
            isinstance(current_entries.get(path), dict)
            and _cover_selection_values(current_entries[path]) == values
            for path, values in baseline.items()
        )

    scope = select_scan_cache_adapter(config).assert_legacy_cover_mutation_allowed(track_paths=paths)
    expected_album_id = job.get("album_id")
    if type(expected_album_id) is not int or expected_album_id <= 0:
        return False, True
    retained_album_id = job.get("_cover_mutation_album_id", expected_album_id)
    if retained_album_id != expected_album_id or scope["album_id"] != expected_album_id:
        return False, True
    if album_ids and album_ids != {expected_album_id}:
        return False, True

    def recover(fresh_scope):
        paths_still_owned = (
            Path(job["folder"]).resolve() == folder
            and cover_path.resolve() == selected
            and selected.resolve().is_relative_to(folder)
            and all(Path(path).resolve().is_relative_to(folder) for path in paths)
        )
        if not state_is_current() or not paths_still_owned or not selected.is_file():
            raise RuntimeError("Recovered cover selection changed before mutation.")
        revision = cover_revision_for_path(selected)
        if all(entry.get("cover_path") == str(selected) and entry.get("cover_revision") == revision for entry in entries.values()):
            return CoverMutationEffect()
        return CoverMutationEffect(
            selection={"selected_cover_path": selected, "cover_revision": revision},
            value=revision,
        )

    def commit_current(commit_action, effect):
        with cache_lock:
            if not state_is_current():
                raise RuntimeError("Recovered cover selection changed before commit.")
            result = commit_action()
            if effect.selection is None:
                return result
            selection = dict.fromkeys(_COVER_SELECTION_FIELDS)
            selection.update(cover_path=str(selected), cover_revision=effect.value, cover_selection_origin="automatic")
            current_entries = library_state["file_cache"]
            for path, entry in entries.items():
                entry.update(selection)
                current_entries[path].update(selection)
            return result

    result = run_cover_mutation_for_config(
        config, track_paths=paths, album_root=folder, source_paths=(selected,),
        expected_album_id=expected_album_id,
        expected_inventory_mutation_revision=expected_inventory_mutation_revision,
        selection_options={
            "cover_selection_origin": "automatic", "reject_if_user_controlled": True,
            # A targeted run's job holds only its own album's files, so the folder's other albums are read here.
            "reject_if_mixed_album_folder": True,
            "expected_cover_state": (expected_origin or None, expected_revision or None),
        },
        mutate=recover, commit_guard=commit_current,
    )
    if any(value for key, value in result.items() if key.startswith("blocked_by_")):
        return False, True
    return result.get("value") is not None, False


def _automatic_candidate_payload(candidate: object) -> dict[str, object]:
    if isinstance(candidate, Mapping):
        return dict(candidate)
    if isinstance(candidate, CoverCandidate):
        return cover_candidate_to_lookup_match(candidate, lookup_group="services")
    return {
        "source": getattr(candidate, "source", ""),
        "source_label": getattr(candidate, "source", ""),
        "url": getattr(candidate, "url", ""),
        "thumbnail_url": getattr(candidate, "url", ""),
        "width": getattr(candidate, "width", 0),
        "height": getattr(candidate, "height", 0),
        "score": getattr(candidate, "score", 0.0),
        "artist": getattr(candidate, "matched_artist", ""),
        "album": getattr(candidate, "matched_album", ""),
        "year": getattr(candidate, "matched_year", None),
    }


def _build_automatic_cover_write_guard(
    *,
    config: dict[str, object],
    folder: Path,
    track_paths: set[str],
    automatic_write_is_current: Callable[[], bool] | None = None,
    expected_inventory_mutation_revision: int | None = None,
    expected_album_id: int | None = None,
    publish_selection: Callable[[dict[str, object]], None] | None = None,
    cache_lock=None,
) -> Callable[..., object]:
    if automatic_write_is_current is not None and cache_lock is None:
        raise ValueError("Automatic cover currentness requires the runtime cache lock.")
    if expected_album_id is None:
        scope = select_scan_cache_adapter(config).assert_legacy_cover_mutation_allowed(track_paths=track_paths)
        expected_album_id = scope["album_id"]

    def automatic_write_guard(
        write_action: Callable[[], object], *, cover_selection_origin: str,
    ) -> object:
        if str(cover_selection_origin or "").strip().casefold() != "automatic":
            raise ValueError("Automatic cover writes require automatic selection origin.")
        prepared_bytes = getattr(write_action, "prepared_cover_bytes", None)
        if not isinstance(prepared_bytes, bytes) or not prepared_bytes:
            raise RuntimeError("Automatic cover write is missing its prepared image bytes.")
        target = folder / "cover.jpg"
        if Path(getattr(write_action, "selected_cover_path", target)) != target:
            raise ValueError("Automatic cover target differs from its reserved source.")
        preserve_user = bool(getattr(write_action, "preserve_user_ownership", False))
        replace_legacy = bool(getattr(write_action, "replace_legacy_user_selection", False))
        expected_revision = str(getattr(write_action, "expected_cover_revision", "") or "").strip()
        if preserve_user and not expected_revision:
            raise RuntimeError("Same-art automatic upgrade is missing its guarded baseline.")
        # Decoded here, outside the transaction: nothing decodes under the publication lock.
        same_art = target.is_file() and images_are_visually_similar(target, prepared_bytes)
        if preserve_user:
            # Recheck this exact source revision after source locks, before promotion.
            if not same_art or cover_revision_for_path(target) != expected_revision:
                return False
        if automatic_write_is_current is not None and not automatic_write_is_current():
            return False

        def mutate(fresh_scope):
            if automatic_write_is_current is not None and not automatic_write_is_current():
                raise RuntimeError("Automatic cover refresh changed before mutation.")
            if preserve_user and (not target.is_file() or cover_revision_for_path(target) != expected_revision):
                raise RuntimeError("Same-art automatic upgrade source changed before mutation.")
            promotion = begin_prepared_remote_cover_promotion(
                folder, prepared_bytes,
                reserved_cover_variant_path=fresh_scope["reserved_cover_variant_path"],
            )
            if promotion is None:
                raise RuntimeError("Prepared automatic cover could not be written.")
            return cover_promotion_effect(
                promotion,
                local_cover_width=getattr(write_action, "local_cover_width", None),
                local_cover_height=getattr(write_action, "local_cover_height", None),
            )

        def commit_current(commit_action, effect):
            with cache_lock if cache_lock is not None else nullcontext():
                if automatic_write_is_current is not None and not automatic_write_is_current():
                    raise RuntimeError("Automatic cover refresh changed before commit.")
                result = commit_action()
                if publish_selection is not None:
                    selection = dict.fromkeys(_COVER_SELECTION_FIELDS)
                    selection.update(
                        cover_path=str(effect.value),
                        cover_revision=effect.selection["cover_revision"],
                        cover_selection_origin="user" if preserve_user else "automatic",
                        local_cover_width=effect.selection.get("local_cover_width"),
                        local_cover_height=effect.selection.get("local_cover_height"),
                    )
                    # Preserve proven user provenance for a same-art upgrade.
                    if preserve_user:
                        selection.pop("cover_selection_provenance")
                    publish_selection(selection)
                return result

        result = run_cover_mutation_for_config(
            config, track_paths=track_paths, album_root=folder,
            source_paths=(target,), affected_paths=(target,),
            reserve_variant_bytes=prepared_bytes,
            expected_inventory_mutation_revision=expected_inventory_mutation_revision,
            expected_album_id=expected_album_id,
            selection_options={
                "cover_selection_origin": "user" if preserve_user else "automatic",
                "reject_if_user_controlled": not (preserve_user or replace_legacy),
                "reject_if_mixed_album_folder": True,
                "replaced_cover_paths": tuple({str(target), str(target.resolve())}),
                "replacement_is_same_art": same_art,
                "automatic_file_write": True,
                "reject_if_explicit_selection": replace_legacy,
                "expected_cover_state": ("user", getattr(write_action, "legacy_selected_cover_revision", None)) if replace_legacy else None,
                "expected_cover_selection_origin": "user" if preserve_user else None,
                "expected_cover_revision": expected_revision if preserve_user else None,
            },
            mutate=mutate, commit_guard=commit_current,
        )
        if result.get("blocked_by_mixed_album_folder"):
            write_action.blocked_reason = "mixed_album_folder"
            return False
        if any(value for key, value in result.items() if key.startswith("blocked_by_")):
            return False
        return result["value"]

    return automatic_write_guard


def execute_cover_job(
    *,
    job: dict[str, object],
    image_extensions: set[str],
    user_agent: str,
    cover_cache,
    force_search: bool,
    allow_apple_web_fallback: bool,
    allow_apple_web_fallback_when_has_cover: bool,
    negative_cache_ttl_seconds: float | None,
    enabled_provider_groups: object = None,
    config: dict[str, object] | None = None,
    candidate_callback: Callable[..., object] | None = None,
    automatic_write_guard: Callable[..., object] | None = None,
    automatic_write_is_current: Callable[[], bool] | None = None,
    automatic_cover_publisher: Callable[[dict[str, object]], None] | None = None,
    expected_inventory_mutation_revision: int | None = None,
    cache_lock=None,
    search_run: cover_refresh_provider.AutomaticCoverSearchRun | None = None,
) -> tuple[Path | None, bool, dict[str, object]]:
    folder = job["folder"]
    artist = str(job.get("artist") or "")
    album = str(job.get("album") or "")
    expected_album_id = job.get("album_id")
    if config is not None:
        try:
            if type(expected_album_id) is not int or expected_album_id <= 0:
                raise OrderedCoverSelectionConflict("Queued album identity could not be verified.")
            if job.get("_cover_mutation_album_id", expected_album_id) != expected_album_id:
                raise OrderedCoverSelectionConflict("Queued album identity changed before artwork lookup.")
            scope = select_scan_cache_adapter(config).assert_legacy_cover_mutation_allowed(
                track_paths={str(path) for path in job.get("track_paths") or []},
            )
            if scope["album_id"] != expected_album_id:
                raise OrderedCoverSelectionConflict("Queued album identity changed before artwork lookup.")
            job["_cover_mutation_album_id"] = expected_album_id
        except Exception as exc:
            return None, False, {
                "reason": (
                    "ordered_cover_selection_conflict"
                    if isinstance(exc, OrderedCoverSelectionConflict)
                    else "cover_selection_preflight_failed"
                ),
                "selection_conflict": True,
                "resolver_trace": [],
            }
    committed_selection = None

    def publish_selection(selection):
        nonlocal committed_selection
        if automatic_cover_publisher is not None:
            automatic_cover_publisher(selection)
        committed_selection = dict(selection)

    try:
        provider_kwargs = {
            "folder": folder,
            "artist": artist,
            "album": album,
            "edition": str(job.get("edition") or "").strip() or None,
            "year": int(job["year"]) if isinstance(job.get("year"), int) else None,
            "image_extensions": image_extensions,
            "cache": cover_cache,
            "user_agent": user_agent,
            "force_search": force_search,
            "allow_apple_web_fallback": allow_apple_web_fallback,
            "allow_apple_web_fallback_when_has_cover": allow_apple_web_fallback_when_has_cover,
            "negative_cache_ttl_seconds": negative_cache_ttl_seconds,
        }
        if config is not None or "cover_selection_origin" in job:
            stored_origin = str(
                job.get("cover_selection_origin") or "automatic"
            ).strip().casefold()
            provider_kwargs["cover_selection_origin"] = (
                stored_origin if stored_origin in {"user", "automatic"} else "automatic"
            )
            provider_kwargs["reject_if_user_controlled"] = True
            for field in ("cover_selection_provenance", "selected_cover_revision", "selected_remote_cover_url", "selected_remote_cover_width", "selected_remote_cover_height"):
                provider_kwargs[field] = job.get(field)
        if "selected_cover_path" in job:
            provider_kwargs["selected_cover_path"] = job["selected_cover_path"]
        effective_candidate_callback = candidate_callback or job.get("candidate_callback")
        if callable(effective_candidate_callback):
            provider_kwargs["candidate_callback"] = effective_candidate_callback
        effective_write_guard = automatic_write_guard
        if (
            effective_write_guard is None
            and config is not None
            and provider_kwargs.get("cover_selection_origin") in {"automatic", "user"}
        ):
            track_paths = {
                str(path or "").strip()
                for path in job.get("track_paths") or []
                if str(path or "").strip()
            }
            if track_paths:
                effective_write_guard = _build_automatic_cover_write_guard(
                    config=config,
                    folder=Path(folder),
                    track_paths=track_paths,
                    automatic_write_is_current=automatic_write_is_current,
                    expected_inventory_mutation_revision=expected_inventory_mutation_revision,
                    cache_lock=cache_lock,
                    expected_album_id=expected_album_id,
                    publish_selection=publish_selection,
                )
        elif effective_write_guard is not None and automatic_write_is_current is not None:
            underlying_write_guard = effective_write_guard

            def effective_write_guard(write_action, **kwargs):
                if not automatic_write_is_current():
                    return False
                return underlying_write_guard(write_action, **kwargs)

        if effective_write_guard is not None:
            provider_kwargs["automatic_write_guard"] = effective_write_guard
        if enabled_provider_groups is not None:
            provider_kwargs["enabled_provider_groups"] = enabled_provider_groups
        if search_run is not None:
            provider_kwargs["search_remote_cover_func"] = lambda **kwargs: (
                cover_refresh_provider.search_primary_remote_cover(**kwargs, search_run=search_run)
            )
        cover_path, downloaded, detail = cover_refresh_provider.ensure_best_cover_for_folder(**provider_kwargs)
        if committed_selection is not None:
            detail["committed_cover_selection"] = committed_selection
            detail["runtime_selection_published"] = automatic_cover_publisher is not None
        return cover_path, downloaded, detail
    except CoverMutationCommitUncertainError:
        return None, False, {
            "reason": "cover_selection_commit_uncertain", "persisted": None,
            "selection_conflict": True, "resolver_trace": [],
        }
    except CoverMutationFinalizationError:
        return None, False, {
            "reason": "cover_selection_finalization_failed", "persisted": True,
            "selection_conflict": True, "resolver_trace": [],
        }
    except OrderedCoverSelectionConflict:
        return None, False, {
            "reason": "ordered_cover_selection_conflict",
            "selection_conflict": True,
            "resolver_trace": [],
        }
    except Exception as exc:
        if committed_selection is not None:
            return None, False, {
                "reason": "cover_selection_finalization_failed", "persisted": True,
                "selection_conflict": True, "resolver_trace": [],
                "committed_cover_selection": committed_selection,
                "runtime_selection_published": automatic_cover_publisher is not None,
                "error": str(exc),
            }
        _LOGGER.warning("Cover refresh failed for %s: %s", folder, exc)
        return (
            (cover_refresh_provider.validated_selected_cover_path(str(job["selected_cover_path"]))
             if job.get("selected_cover_path") else find_cover_image(folder, image_extensions)),
            False,
            {
                "artist": artist,
                "album": album,
                "year": int(job["year"]) if isinstance(job.get("year"), int) else None,
                "folder": str(folder),
                "force_search": force_search,
                "reason": "exception_during_cover_fetch",
                "error": str(exc),
            },
        )


def run_cover_jobs(
    *,
    get_state: StateGetter,
    config,
    logger,
    cache_lock,
    jobs: list[dict[str, object]],
    file_cache: dict[str, dict[str, object]],
    separate_release_keys: set[str],
    image_extensions: set[str],
    user_agent: str,
    cover_cache,
    scan_generation: int | None = None,
    cover_generation: int | None = None,
    expected_inventory_mutation_revision: int | None = None,
    force_search: bool = False,
    allow_apple_web_fallback: bool = False,
    allow_apple_web_fallback_when_has_cover: bool = True,
    negative_cache_ttl_seconds: float | None = None,
    job_workers: int = 1,
    republish_changed_albums_only: bool = False,
) -> dict[str, object]:
    # Every album's cover commit in this run, from any job worker, shares one
    # Postgres connection (one transaction each), not one connection per album.
    processed = True  # a failed run may already have committed albums
    try:
        with shared_scan_cache_connection(config):
            result = _run_cover_jobs(
                get_state=get_state, config=config, logger=logger, cache_lock=cache_lock, jobs=jobs,
                file_cache=file_cache, separate_release_keys=separate_release_keys,
                image_extensions=image_extensions, user_agent=user_agent, cover_cache=cover_cache,
                scan_generation=scan_generation, cover_generation=cover_generation,
                expected_inventory_mutation_revision=expected_inventory_mutation_revision,
                force_search=force_search, allow_apple_web_fallback=allow_apple_web_fallback,
                allow_apple_web_fallback_when_has_cover=allow_apple_web_fallback_when_has_cover,
                negative_cache_ttl_seconds=negative_cache_ttl_seconds, job_workers=job_workers,
                republish_changed_albums_only=republish_changed_albums_only,
            )
        # Not "changed": a run aborted by a newer scan or cover generation reports False after committing albums.
        processed = bool(result.get("processed"))
        return result
    finally:
        if processed:
            # The run's committed albums are journaled for relations (migration 0108): one keyed drain per run.
            from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain

            queue_journaled_relation_drain(config)


def _run_cover_jobs(
    *,
    get_state: StateGetter,
    config,
    logger,
    cache_lock,
    jobs: list[dict[str, object]],
    file_cache: dict[str, dict[str, object]],
    separate_release_keys: set[str],
    image_extensions: set[str],
    user_agent: str,
    cover_cache,
    scan_generation: int | None,
    cover_generation: int | None,
    expected_inventory_mutation_revision: int | None,
    force_search: bool,
    allow_apple_web_fallback: bool,
    allow_apple_web_fallback_when_has_cover: bool,
    negative_cache_ttl_seconds: float | None,
    job_workers: int,
    republish_changed_albums_only: bool,
) -> dict[str, object]:
    library_state = get_state()
    changed = False
    runtime_cover_updates: dict[str, tuple[tuple[object, ...], dict[str, object]]] = {}
    write_backs_before_run = write_back_sequence(library_state)
    failed = 0
    skipped = 0
    downloaded_count = 0
    downloaded_paths: list[str] = []
    job_results: list[dict[str, object]] = []
    provider_outcome_error: Exception | None = None
    search_run = cover_refresh_provider.AutomaticCoverSearchRun()
    miss_reasons = {
        "remote_search_returned_no_candidate",
        "remote_search_timed_out",
        "remote_search_failed",
        "candidate_download_failed",
        "candidate_decode_failed",
        "write_returned_no_file",
        "exception_during_cover_fetch",
    }
    # An album on an offline drive or share is never searched, published or changed.
    unreachable_roots = _unreachable_album_roots(config, jobs, file_cache)
    reachable_jobs = [job for job in jobs if id(job) not in unreachable_roots]

    def owns_progress() -> bool:
        current = get_state()
        return (
            current is library_state
            and (cover_generation is None or int(current.get("cover_generation") or 0) == cover_generation)
            and (scan_generation is None or int(current.get("scan_generation") or 0) == scan_generation)
        )

    def publish_automatic_selection(job, selection):
        # Called only inside the mutation's short runtime commit guard.
        current_entries = library_state.get("file_cache") or {}
        paths = {str(path) for path in job.get("track_paths") or []}
        if any(not isinstance(current_entries.get(path), dict) for path in paths):
            raise RuntimeError("Automatic cover runtime membership changed after commit.")
        for path in paths:
            current_entries[path].update(selection)
            if isinstance(file_cache.get(path), dict):
                file_cache[path].update(selection)

        for album in library_state.get("albums") or []:
            tracks = [track for track in getattr(album, "tracks", ()) if str(getattr(track, "path", "")) in paths]
            if tracks:
                for item in (album, *tracks):
                    for field, value in selection.items():
                        setattr(item, field, value)
        from music_app.services.problematic_albums import invalidate_problematic_albums_payload_cache
        from music_app.services.utility_rules import invalidate_utility_rules_payload_cache
        invalidate_problematic_albums_payload_cache(library_state)
        invalidate_utility_rules_payload_cache(library_state)

    def commit_if_current(commit_action):
        # Repository SQL and row locks precede this short runtime-lock section.
        with cache_lock:
            if not owns_progress():
                raise _CoverRefreshSuperseded("Cover refresh generation changed before commit.")
            return commit_action()

    def write_authority_if_current(write_action: Callable[[], object]) -> bool:
        with cache_lock:
            if not owns_progress():
                return False
        try:
            # Every durable action also uses commit_if_current at its repository
            # boundary, so a generation change after this early check rolls back.
            write_action()
        except _CoverRefreshSuperseded:
            return False
        return True

    candidate_publishers: dict[int, object] = {}
    settled_publishers: set[int] = set()
    candidate_callbacks: dict[int, Callable[..., object]] = {}
    selected_cover_baselines = {
        id(job): {str(path): _cover_selection_values(entry)
                  for path in job.get("track_paths") or []
                  if isinstance(entry := file_cache.get(str(path)), dict)}
        for job in reachable_jobs if job.get("selected_cover_path")
    }

    # Jobs without a known album id are resolved together, over one connection,
    # not with one query per job. Planning already left out mixed-album folders.
    unresolved_jobs = [
        job for job in reachable_jobs
        if not (isinstance(job.get("album_id"), int) and job["album_id"] > 0)
    ]
    resolved_album_ids: dict[int, int | None] = {}
    if unresolved_jobs:
        try:
            resolved_album_ids = dict(zip(
                map(id, unresolved_jobs),
                AlbumCoverCandidateSnapshotRepository(config).resolve_album_ids_for_track_path_sets([
                    {str(track_path) for track_path in (job.get("track_paths") or []) if str(track_path).strip()}
                    for job in unresolved_jobs
                ]),
            ))
        except Exception as exc:
            logger.warning("Automatic candidate snapshot album lookup failed error=%r", exc)
    for job in reachable_jobs:
        album_id = job.get("album_id")
        try:
            repository = AlbumCoverCandidateSnapshotRepository(config, commit_guard=commit_if_current)
            if not isinstance(album_id, int) or album_id <= 0:
                album_id = resolved_album_ids.get(id(job))
            if not isinstance(album_id, int) or album_id <= 0:
                continue
            publisher = AlbumCoverCandidatePublisher(
                repository,
                album_id=album_id,
                search_generation=str(uuid.uuid4()),
                search_kind="automatic",
            )
            if not write_authority_if_current(publisher.begin_candidate_generation):
                continue
            candidate_publishers[id(job)] = publisher

            def publish_candidate(
                candidate: object,
                *,
                automatic_improvement: bool = False,
                _publisher=publisher,
                _album_id=album_id,
            ) -> None:
                try:
                    def publish_if_current() -> None:
                        candidate_payload = _automatic_candidate_payload(candidate)
                        accepted = _publisher.publish_candidates([candidate_payload])
                        mark_improvement = getattr(
                            _publisher, "mark_automatic_improvement", None
                        )
                        candidate_id_for = getattr(_publisher, "candidate_id_for", None)
                        if (
                            accepted
                            and automatic_improvement
                            and callable(mark_improvement)
                            and owns_progress()
                        ):
                            qualifying_candidate_id = (
                                candidate_id_for(candidate_payload)
                                if callable(candidate_id_for)
                                else None
                            )
                            mark_improvement(qualifying_candidate_id)

                    write_authority_if_current(publish_if_current)
                except Exception as exc:
                    logger.warning(
                        "Automatic candidate snapshot publication failed album_id=%s error=%r",
                        _album_id,
                        exc,
                    )

            candidate_callbacks[id(job)] = publish_candidate
        except Exception as exc:
            logger.warning(
                "Automatic candidate snapshot publisher initialization failed album_id=%s error=%r",
                album_id,
                exc,
            )

    def settle_candidate_publisher(
        job: dict[str, object], detail: Mapping[str, object] | None
    ) -> None:
        publisher = candidate_publishers.get(id(job))
        if publisher is None or id(job) in settled_publishers:
            return
        settled_publishers.add(id(job))
        reason = str((detail or {}).get("reason") or "")
        terminal = (
            getattr(publisher, "fail", None)
            if detail is None or reason in miss_reasons
            else getattr(publisher, "complete", None)
        )
        fail = getattr(publisher, "fail", None)
        if not callable(terminal):
            return
        try:
            # A run that lost its progress (a newer scan or cover pass) still ends its own generation: the snapshot
            # left "running" forever otherwise (sandbox2, 11 automatic snapshots since September). Ending it is
            # status housekeeping on this generation only, never a cover choice, so it needs no write authority.
            if not write_authority_if_current(terminal) and callable(fail):
                fail()
        except Exception as exc:
            logger.warning(
                "Automatic candidate snapshot terminal update failed album_id=%s error=%r",
                job.get("album_id"),
                exc,
            )

    def acknowledge_applied_automatic_improvement(
        job: dict[str, object], downloaded: bool, detail: Mapping[str, object]
    ) -> None:
        if not downloaded or str(detail.get("reason") or "") != "cover_written":
            return
        publisher = candidate_publishers.get(id(job))
        mark_seen = getattr(publisher, "mark_automatic_improvement_seen", None)
        if not callable(mark_seen):
            return
        try:
            write_authority_if_current(mark_seen)
        except Exception as exc:
            logger.warning(
                "Applied automatic candidate acknowledgement failed album_id=%s error=%r",
                job.get("album_id"),
                exc,
            )

    def persist_job_provider_outcomes(job, detail):
        nonlocal provider_outcome_error
        if not config or job.get("album_id") is None:
            return
        provider_outcomes = {}
        for trace_item in detail.get("resolver_trace") or []:
            if not isinstance(trace_item, Mapping):
                continue
            provider = str(trace_item.get("resolver") or "").strip("_").lower()
            status = str(trace_item.get("status") or "").lower()
            reason = str(trace_item.get("reason") or "").lower()
            if not provider:
                continue
            provider_outcomes[provider] = {
                "category": "recovered" if status == "matched" else ("no_candidate" if status == "no_candidate" else ("timeout" if "timeout" in reason else (
                    "rate_limit_quota" if "quota" in reason or "429" in reason else "server_network"
                ))),
                "http_status": trace_item.get("http_status"),
                "retry_at": trace_item.get("retry_at"),
            }
        if provider_outcomes:
            try:
                write_authority_if_current(
                    lambda: persist_cover_provider_outcomes(
                        config, album_id=job.get("album_id"),
                        album_key=job.get("album_key"), outcomes=provider_outcomes,
                        commit_guard=commit_if_current,
                    )
                )
            except Exception as exc:
                logger.warning(
                    "Automatic provider outcome persistence failed album_id=%s error=%r",
                    job.get("album_id"), exc,
                )
                if provider_outcome_error is None:
                    provider_outcome_error = exc

    def record_job_outcome(index, job, cover_path, downloaded, detail):
        nonlocal failed, skipped, downloaded_count
        cover_value = str(cover_path) if cover_path else None
        has_cover = bool(cover_value)
        reason = str(detail.get("reason") or "")
        detail.update(downloaded=downloaded, has_cover=has_cover, cover_path=cover_value)
        job_results.append(detail)
        if reason in {"remote_provider_group_disabled", "library_root_unavailable"} or (
            # Also when the album's missing-file flag took the reason's place: a refusal is not a failure.
            {"mixed_album_folder", "automatic_write_blocked_by_user_selection"} & {reason, detail.get("search_reason")}
        ):
            terminal_category = "skipped"
            skipped += 1
        elif reason == "cover_selection_recovery_failed" or ("persisted" in detail and detail.get("selection_conflict")):
            terminal_category = "failed"
            failed += 1
        elif downloaded:
            terminal_category = "downloaded"
            downloaded_count += 1
            written_path = str(detail.get("written_path") or cover_value or "").strip()
            if written_path:
                downloaded_paths.append(written_path)
        elif not has_cover:
            terminal_category = "failed"
            failed += 1
        else:
            terminal_category = "skipped"
            skipped += 1
        with cache_lock:
            if owns_progress():
                library_state["covers_spotify_quota_exceeded"] = search_run.spotify_disabled
                library_state["covers_completed"] = int(library_state.get("covers_completed") or 0) + 1
                if terminal_category == "downloaded":
                    library_state["covers_downloaded"] = int(library_state.get("covers_downloaded") or 0) + 1
                library_state["covers_current_folder"] = str(job["folder"])
                # Queue position is retained for older clients; completed counts results.
                library_state["covers_processed"] = max(
                    int(library_state.get("covers_processed") or 0), index,
                )
        log_job_event(
            config, logger if callable(getattr(logger, "log", None)) else _LOGGER,
            "Cover fetch outcome", level="info",
            album_id=job.get("album_id"), artist=str(job.get("artist") or ""),
            album=str(job.get("album") or ""), folder=str(job["folder"]),
            reason=reason, terminal_category=terminal_category,
            downloaded=downloaded, has_cover=has_cover, force_search=force_search,
            elapsed_ms=float(detail.get("elapsed_ms") or 0.0),
            resolver_trace=detail.get("resolver_trace") or [],
            provider_outcome_persistence_uncertain=provider_outcome_error is not None,
        )

    def apply_job_result(index: int, job: dict[str, object], cover_path: Path | None, downloaded: bool, detail: dict[str, object]) -> None:
        nonlocal changed
        if cover_path and not downloaded and job.get("shared_album_folder") and not job.get("strict_album_folder"):
            # Several albums share this folder without forming a real multi-album folder (owner, 2026-11-24):
            # the safeguard drops automatic folder art there, so recovery writes none. The search still ran.
            detail.update(search_reason=detail.get("reason"), reason="mixed_album_folder", selection_conflict=True)
            cover_path = None
        folder = job["folder"]
        artist = str(job.get("artist") or "")
        album = str(job.get("album") or "")
        retained_selection = bool(
            cover_path and not downloaded and job.get("selected_cover_path")
            and Path(str(job["selected_cover_path"])) == Path(cover_path)
        )
        selection_changed = bool(detail.get("selection_conflict"))
        if retained_selection:
            paths = {str(path) for path in job.get("track_paths") or []}
            current_entries = get_state().get("file_cache") or {}
            baseline = selected_cover_baselines.get(id(job), {})
            same_album = bool(paths) and all(
                isinstance(current_entries.get(path), dict)
                and current_entries[path].get("album_id") == job.get("album_id")
                for path in paths
            )
            if not owns_progress() or not same_album or set(baseline) != paths or any(
                _cover_selection_values(current_entries[path]) != baseline[path] for path in paths
            ):
                selection_changed = True
                cover_path = None
                if owns_progress() and same_album:
                    current_paths = {str(current_entries[path].get("cover_path") or "") for path in paths}
                    if len(current_paths) == 1:
                        cover_path = cover_refresh_provider.validated_selected_cover_path(current_paths.pop())
                detail["reason"] = "selected_cover_changed_during_fetch"
                detail["selection_conflict"] = True
        cover_value = str(cover_path) if cover_path else None
        committed_selection = detail.get("committed_cover_selection")
        runtime_published = bool(detail.get("runtime_selection_published"))
        written_revision: str | None = (
            str(committed_selection.get("cover_revision") or "")
            if isinstance(committed_selection, dict) else None
        )
        if runtime_published:
            changed = True
        if cover_path and written_revision is None:
            written_path = Path(str(detail.get("written_path") or cover_value or "").strip())
            if written_path.is_file() and written_path.resolve().is_relative_to(Path(folder).resolve()):
                written_revision = cover_revision_for_path(written_path)
                detail["cover_revision"] = written_revision
        if written_revision is not None:
            detail["cover_revision"] = written_revision
        has_cover = bool(cover_value)
        detail["downloaded"] = downloaded
        detail["has_cover"] = has_cover
        detail["cover_path"] = cover_value
        persist_job_provider_outcomes(job, detail)
        if provider_outcome_error is not None:
            record_job_outcome(index, job, cover_path, downloaded, detail)
            return

        logger.verbose(
            "Cover fetch processed artist=%r album=%r folder=%r downloaded=%s has_cover=%s",
            artist,
            album,
            str(folder),
            downloaded,
            has_cover,
        )

        reason = str(detail.get("reason") or "")
        if not downloaded and not has_cover and reason != "remote_provider_group_disabled":
            if reason in miss_reasons and callable(getattr(logger, "log", None)):
                log_job_event(
                    config,
                    logger,
                    "Cover art update failed",
                    level="warning",
                    artist=artist,
                    album=album,
                    folder=str(folder),
                    status="missing_cover_art",
                    reason=str(detail.get("reason") or ""),
                    force_search=force_search,
                    elapsed_ms=detail.get("elapsed_ms"),
                    resolver_trace=detail.get("resolver_trace"),
                )
        elapsed_ms = float(detail.get("elapsed_ms") or 0.0)
        if (
            elapsed_ms >= _SLOW_COVER_FETCH_LOG_THRESHOLD_MS
            and callable(getattr(logger, "log", None))
        ):
            log_job_event(
                config,
                logger,
                "Cover fetch slow",
                level="info",
                artist=artist,
                album=album,
                folder=str(folder),
                reason=str(detail.get("reason") or ""),
                downloaded=downloaded,
                has_cover=has_cover,
                force_search=force_search,
                elapsed_ms=elapsed_ms,
                resolver_trace=detail.get("resolver_trace"),
            )

        recovering_selection = bool(cover_path and not downloaded and not retained_selection and not selection_changed)
        if recovering_selection:
            try:
                recovered, conflict = _recover_existing_cover_selection(
                    config=config, job=job, cover_path=Path(cover_path),
                    file_cache=file_cache, get_state=get_state, library_state=library_state,
                    cache_lock=cache_lock, scan_generation=scan_generation,
                    cover_generation=cover_generation,
                        expected_inventory_mutation_revision=expected_inventory_mutation_revision,
                )
            except CoverMutationCommitUncertainError:
                recovered, conflict = False, True
                detail.update(reason="cover_selection_commit_uncertain", persisted=None, selection_conflict=True)
            except CoverMutationFinalizationError:
                recovered, conflict = False, True
                detail.update(reason="cover_selection_finalization_failed", persisted=True, selection_conflict=True)
            except Exception as exc:
                origin = exc.__traceback__
                while origin.tb_next is not None:
                    origin = origin.tb_next
                log_job_event(
                    config, logger if callable(getattr(logger, "log", None)) else _LOGGER,
                    "Cover selection recovery failed", level="error",
                    stage="recover_existing_cover_selection",
                    queue_index=index, queue_total=len(jobs),
                    error_type=type(exc).__name__,
                    origin_frame={
                        "module": Path(origin.tb_frame.f_code.co_filename).name,
                        "function": origin.tb_frame.f_code.co_name,
                        "line": origin.tb_lineno,
                    },
                )
                if not isinstance(exc, CoverSelectionWithoutAlbum):
                    detail["reason"] = "cover_selection_recovery_failed"
                    detail["error_type"] = type(exc).__name__
                    record_job_outcome(index, job, cover_path, False, detail)
                    return
                # Loose tracks have no album to hold a cover; nothing was saved,
                # so only this folder fails and the rest of the queue goes on.
                recovered, conflict = False, False
                detail["reason"] = "no_album_record"
            changed = changed or recovered
            if conflict:
                detail["recovery_conflict"] = True
                detail.setdefault("recovery_reason", "recovered_cover_selection_conflict")
                if "persisted" not in detail:
                    # As for a missing selected file below, the reason it replaces stays as the search's.
                    detail.update(search_reason=reason, reason="recovered_cover_selection_conflict")
                log_job_event(
                    config, logger if callable(getattr(logger, "log", None)) else _LOGGER,
                    "Existing cover metadata recovery skipped because selection could not be verified",
                    level="warning", reason="recovered_cover_selection_conflict",
                )

        if not downloaded and not cover_path and not selection_changed and reason != "remote_provider_group_disabled" and any(
            isinstance(entry := file_cache.get(str(track_path)), dict) and entry.get("cover_path")
            for track_path in job.get("track_paths") or []
        ):
            # A search that finds nothing never clears a saved cover, whatever
            # its origin: the choice stays, flagged missing, until a real find
            # replaces it or its file comes back.
            detail.update(
                search_reason=reason, reason="selected_cover_file_missing",
                message=_SELECTED_COVER_FILE_MISSING_MESSAGE,
            )

        for track_path in job.get("track_paths") or []:
            if recovering_selection or retained_selection or selection_changed or runtime_published:
                continue
            entry = file_cache.get(str(track_path))
            if not isinstance(entry, dict):
                continue
            if reason in {"automatic_write_blocked_by_user_selection", "mixed_album_folder"}:
                continue
            if not downloaded and (
                str(job.get("cover_selection_origin") or "").strip().casefold() == "user"
                or str(entry.get("cover_selection_origin") or "").strip().casefold() == "user"
            ):
                # Finding a file beside an album is not a new user selection.
                # Only the guarded writer may publish a user-owned improvement.
                continue
            desired_selection_origin = (
                "user"
                if not detail.get("legacy_user_selection_replaced") and str(job.get("cover_selection_origin") or "").strip().casefold()
                == "user"
                else "automatic"
            )
            local_cover_changed = entry.get("cover_path") != cover_value or bool(
                written_revision and entry.get("cover_revision") != written_revision
            )
            if downloaded:
                local_cover_changed = local_cover_changed or any(
                    (
                        entry.get("cover_revision") != written_revision,
                        entry.get("cover_selection_origin") != desired_selection_origin,
                        entry.get("local_cover_width") != detail.get("decoded_width"),
                        entry.get("local_cover_height") != detail.get("decoded_height"),
                        entry.get("remote_cover_url") is not None,
                        entry.get("remote_cover_thumbnail_url") is not None,
                        entry.get("remote_cover_source") is not None,
                        entry.get("remote_cover_source_label") is not None,
                        entry.get("remote_cover_album_url") is not None,
                        entry.get("remote_cover_width") is not None,
                        entry.get("remote_cover_height") is not None,
                    )
                )
            if local_cover_changed and (downloaded or cover_path):
                previous_selection = _cover_selection_values(entry)
                entry["cover_path"] = cover_value
                entry["remote_cover_url"] = None
                entry["remote_cover_thumbnail_url"] = None
                entry["remote_cover_source"] = None
                entry["remote_cover_source_label"] = None
                entry["remote_cover_album_url"] = None
                entry["remote_cover_width"] = None
                entry["remote_cover_height"] = None
                if written_revision:
                    entry["cover_revision"] = written_revision
                if downloaded:
                    entry["cover_selection_origin"] = desired_selection_origin
                    entry["local_cover_width"] = detail.get("decoded_width")
                    entry["local_cover_height"] = detail.get("decoded_height")
                runtime_cover_updates[str(track_path)] = (
                    previous_selection,
                    {field: entry.get(field) for field in _COVER_SELECTION_FIELDS},
                )
                changed = True

        record_job_outcome(index, job, cover_path, downloaded, detail)
        # Image selections are committed by the guarded writer per album. Keep
        # lookup outcomes durable too, without republishing the entire inventory.
        if index % 25 == 0:
            cover_cache.save()
        flush_log_handlers_debounced(logger, min_interval_seconds=2.0)

    def finish_job(index, job, cover_path, downloaded, detail):
        if provider_outcome_error is not None:
            settle_candidate_publisher(job, detail)
            persist_job_provider_outcomes(job, detail)
            record_job_outcome(index, job, cover_path, downloaded, detail)
            return
        settle_candidate_publisher(job, detail)
        apply_job_result(index, job, cover_path, downloaded, detail)
        acknowledge_applied_automatic_improvement(job, downloaded, detail)

    try:
        effective_job_workers = max(1, min(int(job_workers or 1), len(jobs) or 1))
        for index, job in enumerate(jobs, start=1):
            if id(job) in unreachable_roots:
                label = unreachable_roots[id(job)]
                record_job_outcome(index, job, None, False, {
                    "artist": str(job.get("artist") or ""),
                    "album": str(job.get("album") or ""),
                    "year": job.get("year") if isinstance(job.get("year"), int) else None,
                    "folder": str(job["folder"]),
                    "reason": "library_root_unavailable",
                    "library_root_label": label,
                    "message": _library_root_unavailable_message(label),
                    "resolver_trace": [],
                })
        not_searched = set(unreachable_roots)
        def stop_before(job) -> bool:
            # A running scan does not stop the lookup (a scan keeps covers saved while it
            # runs); a newer scan, which advances the generation, or a cancel does.
            current_state = get_state()
            if scan_generation is not None and int(current_state.get("scan_generation") or 0) != scan_generation:
                logger.warning(
                    "Cover fetch aborted before folder=%r artist=%r album=%r reason=%s scan_in_progress=%s current_generation=%s expected_generation=%s",
                    str(job.get("folder") or ""),
                    str(job.get("artist") or ""),
                    str(job.get("album") or ""),
                    "scan_generation_changed",
                    bool(current_state.get("scan_in_progress")),
                    int(current_state.get("scan_generation") or 0),
                    scan_generation,
                )
                return True
            if cover_generation is not None and int(current_state.get("cover_generation") or 0) != cover_generation:
                logger.warning(
                    "Cover fetch aborted before folder=%r artist=%r album=%r reason=%s current_cover_generation=%s expected_cover_generation=%s",
                    str(job.get("folder") or ""),
                    str(job.get("artist") or ""),
                    str(job.get("album") or ""),
                    "cover_generation_changed",
                    int(current_state.get("cover_generation") or 0),
                    cover_generation,
                )
                return True
            return False

        # At most `effective_job_workers` albums are searched at once. The next album
        # starts only after one finishes, and only while the run is still current, so
        # a cancel or a new scan stops the queue within one album per worker.
        queue = ((index, job) for index, job in enumerate(jobs, start=1) if id(job) not in not_searched)
        stopped = False

        def start_next(executor, in_flight) -> None:
            nonlocal stopped
            if stopped or provider_outcome_error is not None:
                return
            for index, job in queue:
                if stop_before(job):
                    stopped = True
                    return
                logger.verbose(
                    "Cover fetch queue item index=%s total=%s artist=%r album=%r year=%r folder=%r track_count=%s force_search=%s",
                    index,
                    len(jobs),
                    str(job.get("artist") or ""),
                    str(job.get("album") or ""),
                    job.get("year"),
                    str(job.get("folder") or ""),
                    len(job.get("track_paths") or []),
                    force_search,
                )
                with cache_lock:
                    if owns_progress():
                        library_state["covers_current_folder"] = str(job["folder"])
                        library_state["covers_processed"] = max(
                            int(library_state.get("covers_processed") or 0), index
                        )
                future = executor.submit(
                    # In the run's context, so the job's cover commits share its connection.
                    contextvars.copy_context().run,
                    execute_cover_job,
                    job=job,
                    image_extensions=image_extensions,
                    user_agent=user_agent,
                    cover_cache=cover_cache,
                    force_search=force_search,
                    allow_apple_web_fallback=allow_apple_web_fallback,
                    allow_apple_web_fallback_when_has_cover=allow_apple_web_fallback_when_has_cover,
                    negative_cache_ttl_seconds=negative_cache_ttl_seconds,
                    enabled_provider_groups=config.get("COVER_PROVIDER_GROUPS"),
                    config=config,
                    candidate_callback=candidate_callbacks.get(id(job)),
                    automatic_write_is_current=owns_progress,
                    automatic_cover_publisher=lambda selection, job=job: publish_automatic_selection(job, selection),
                    expected_inventory_mutation_revision=expected_inventory_mutation_revision,
                    cache_lock=cache_lock,
                    search_run=search_run,
                )
                in_flight[future] = (index, job)
                return

        with ThreadPoolExecutor(max_workers=effective_job_workers, thread_name_prefix="albumhaven-cover-job") as executor:
            in_flight: dict[object, tuple[int, dict[str, object]]] = {}
            for _ in range(effective_job_workers):
                start_next(executor, in_flight)
            while in_flight:
                done, _pending = wait(in_flight, return_when=FIRST_COMPLETED)
                for future in done:
                    index, job = in_flight.pop(future)
                    try:
                        cover_path, downloaded, detail = future.result()
                    except Exception as exc:
                        # A guarded persistence failure or provider exception belongs to
                        # this album only. Record it as a terminal outcome and continue
                        # the queue instead of aborting the entire cover pass.
                        logger.warning(
                            "Cover job failed album_id=%s folder=%r error=%r",
                            job.get("album_id"),
                            str(job.get("folder") or ""),
                            exc,
                        )
                        cover_path, downloaded, detail = None, False, {
                            "reason": "exception",
                            "error_type": type(exc).__name__,
                            "error": str(exc),
                            "resolver_trace": [],
                        }
                    finish_job(index, job, cover_path, downloaded, detail)
                    start_next(executor, in_flight)
        if stopped:
            # A stale run publishes nothing, even if an album already in flight finished after the stop.
            changed = False
    finally:
        # A job that never reached its finish (an aborted pass, an exception) still ends the generation it began.
        for job in jobs:
            settle_candidate_publisher(job, None)

    if provider_outcome_error is not None:
        raise provider_outcome_error

    cover_cache.save()
    flush_log_handlers(logger)

    if changed:
        def republish_albums(entries: dict[str, dict[str, object]]) -> None:
            if republish_changed_albums_only:
                # A selected-album refresh rebuilds only the albums its jobs hold.
                job_paths = {str(path) for job in jobs for path in job.get("track_paths") or []}
                rebuild_affected_albums_in_state(library_state, entries, entries, job_paths, separate_release_keys)
            else:
                publish_library_albums(library_state, build_albums_from_file_cache(entries, separate_release_keys))

        def publication_is_current() -> bool:
            current = get_state()
            return (
                current is library_state
                and (cover_generation is None or int(current.get("cover_generation") or 0) == cover_generation)
                and (scan_generation is None or (
                    not current.get("scan_in_progress")
                    and int(current.get("scan_generation") or 0) == scan_generation
                ))
            )

        with cache_lock:
            if publication_is_current():
                current_entries = library_state.get("file_cache") or {}
                for path, (baseline, selection) in runtime_cover_updates.items():
                    entry = current_entries.get(path)
                    # A user's write-back can leave the entry equal to this run's baseline, so that alone proves nothing.
                    if written_back_since(library_state, path, write_backs_before_run):
                        continue
                    # An entry another writer changed meanwhile keeps that change.
                    if isinstance(entry, dict) and _cover_selection_values(entry) == baseline and selection.get("cover_path") is not None:
                        entry.update(selection)
                republish_albums(current_entries)

    with cache_lock:
        if owns_progress():
            if changed:
                record_cover_change(library_state)
            library_state["covers_current_folder"] = ""
            library_state["covers_in_progress"] = False
    result = {
        "changed": changed,
        "processed": len(job_results),
        "downloaded": downloaded_count,
        "skipped": skipped,
        "failed": failed,
        "downloaded_paths": downloaded_paths,
        "job_results": job_results,
    }
    if summary := _cover_run_summary(job_results):
        result["summary"] = summary
    return result
