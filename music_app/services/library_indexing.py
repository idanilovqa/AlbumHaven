from __future__ import annotations

import math
import os
import re
import time
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path, PureWindowsPath
from typing import Mapping

from music_app.services import foreground_requests
from music_app.services.exception_overrides import apply_exception_override
from music_app.services.covers import image_dimensions, is_scans_folder
from music_app.services.cover_workflow import cover_revision_for_path
from music_app.services.library_hydration import find_cover_for_track_folder
from music_app.services.album_local_cover_integrity import clear_ambiguous_folder_covers, is_scans_fallback
from music_app.services.library import build_albums_from_file_cache
from music_app.services.library_album_index import publish_library_albums
from music_app.services.library_audio_formats import LIBRARY_AUDIO_EXTENSIONS
from music_app.services.library_roots import library_category_slug, root_definition_for_path
from music_app.services.library_trash import is_trash_folder
from music_app.services.storage_devices import physical_disk_key
from music_app.services.metadata import (
    entry_awaits_cue_album_tags,
    external_sheet_playing,
    folder_image,
    file_metadata_schema_is_current,
    read_metadata_for_file,
    schema_upgrade_requires_file_read,
    sheet_image,
    stored_upgrade_changed_tags,
    upgrade_stored_file_entry,
    with_cue_album_fields,
)
from music_app.services.cue_program import (
    CueProgram, bind_cue_program, decode_cue_text, parse_cue_program, resolve_cue_timeline,
)


_REMOTE_COVER_KEYS = (
    "remote_cover_url",
    "remote_cover_thumbnail_url",
    "remote_cover_source",
    "remote_cover_source_label",
    "remote_cover_album_url",
    "remote_cover_width",
    "remote_cover_height",
)
_LOCAL_COVER_SELECTION_KEYS = (
    "cover_path", "cover_revision", "cover_selection_origin", "cover_selection_provenance",
    "local_cover_width", "local_cover_height",
)

_DISC_FOLDER_PATTERN = re.compile(r"^(?:cd|disc|disk)\s*[-_. ]*\d+\s*$", re.IGNORECASE)
_SCAN_PROGRESS_FILE_WEIGHT = 0.7
_SCAN_PROGRESS_BYTE_WEIGHT = 0.3
_SCAN_ESTIMATE_MIN_ELAPSED_SECONDS = 3.0
_SCAN_ESTIMATE_MIN_FILES = 12
_SCAN_ESTIMATE_EMA_BLEND = 0.28
_SCAN_FIRST_PARTIAL_ALBUM_PUBLISH_FILES = 250


@dataclass(frozen=True, slots=True)
class CueSourceCandidate:
    source_kind: str
    source_identity: str
    source_bytes: bytes
    revision_sha256: str
    media_paths: tuple[Path, ...]
    program: CueProgram
    root_id: str = ""


def _cue_media_paths(
    program: CueProgram,
    *,
    source_directory: Path,
    root: Path,
    supported_extensions: set[str],
    embedded: bool,
) -> tuple[tuple[Path, ...], CueProgram]:
    media_paths: list[Path] = []
    problems = list(program.problems)
    for source_ref in program.files:
        raw_path = Path(source_ref)
        if raw_path.is_absolute() or PureWindowsPath(source_ref).is_absolute():
            problems.append("CUE FILE reference is absolute.")
            continue
        resolved = (source_directory / raw_path).resolve(strict=False)
        try:
            resolved.relative_to(root)
        except ValueError:
            problems.append("CUE FILE reference escapes the library root.")
            continue
        if resolved.suffix.casefold() not in supported_extensions:
            problems.append("CUE FILE reference uses an unsupported audio format.")
            continue
        if not resolved.is_file():
            problems.append("CUE FILE reference is missing.")
            continue
        if resolved not in media_paths:
            media_paths.append(resolved)
    if not media_paths and (image := (
            # The sheet in a file's own tags is that file's; one beside it may be another album's (``sheet_image``).
            folder_image(source_directory, program.files, supported_extensions) if embedded
            else sheet_image(source_directory, program, supported_extensions))):
        # A CUE sheet always wins: the folder's one image plays it, whatever its FILE line names.
        return (image.resolve(strict=False),), bind_cue_program(program, image.name)
    return tuple(media_paths), replace(program, problems=tuple(dict.fromkeys(problems)))


_OVERSIZED = "CUE source exceeds the size limit."


def discover_cue_sources(
    root: Path,
    candidate_paths: list[Path] | tuple[Path, ...],
    *,
    metadata_by_path: Mapping[str, Mapping[str, object]] | None = None,
    supported_extensions: set[str] | None = None,
    max_bytes: int = 1024 * 1024,
    root_id: str = "",
    root_is_resolved: bool = False,
) -> tuple[CueSourceCandidate, ...]:
    """Discover private external and embedded CUE programs under one root."""
    resolved_root = Path(root) if root_is_resolved else Path(root).resolve(strict=False)
    supported = {
        str(extension).casefold()
        for extension in (supported_extensions or LIBRARY_AUDIO_EXTENSIONS)
    }
    metadata = metadata_by_path or {}
    byte_limit = max(0, int(max_bytes))
    candidates: list[CueSourceCandidate] = []
    seen_paths: set[Path] = set()
    for path in sorted((Path(value) for value in candidate_paths), key=lambda value: str(value).casefold()):
        resolved_path = path.resolve(strict=False)
        if resolved_path in seen_paths:
            continue
        seen_paths.add(resolved_path)
        try:
            relative_path = resolved_path.relative_to(resolved_root)
        except ValueError:
            continue
        # (kind, identity, bytes, the problem that stores the source invalid instead of reading it)
        sources: list[tuple[str, str, bytes, str | None]] = []
        if resolved_path.suffix.casefold() == ".cue" and resolved_path.is_file():
            oversized = resolved_path.stat().st_size > byte_limit
            if oversized:
                source_bytes = b""
            else:
                with resolved_path.open("rb") as source:
                    source_bytes = source.read(byte_limit + 1)
                oversized = len(source_bytes) > byte_limit
            sources.append(("external", relative_path.as_posix(), source_bytes, _OVERSIZED if oversized else None))
        entry = metadata.get(str(path)) or metadata.get(str(resolved_path)) or {}
        embedded = entry.get("embedded_cue") if isinstance(entry, Mapping) else None
        # One image, one track set: an external sheet that plays the image wins over the cuesheet in its tags
        # (``external_sheet_playing``), whichever paths this pass reads.
        if isinstance(embedded, str) and embedded.strip() and external_sheet_playing(resolved_path) is None:
            source_bytes = embedded.encode("utf-8")
            sources.append((
                "embedded", f"{relative_path.as_posix()}#embedded-cue", source_bytes,
                _OVERSIZED if len(source_bytes) > byte_limit else None,
            ))
        # A CD image that cannot be read (``cd_image``) is its track list's stored problem.
        image_problem = entry.get("cd_image_problem") if isinstance(entry, Mapping) else None
        if isinstance(image_problem, str) and image_problem:
            sources.append(("embedded", f"{relative_path.as_posix()}#embedded-cue", b"",
                            f"CD image is not readable: {image_problem}"))
        for source_kind, source_identity, source_bytes, problem in sources:
            if problem:
                source_bytes = b""
                program = parse_cue_program("", source_name=source_identity)
                program = replace(program, problems=(problem,))
                media_paths: tuple[Path, ...] = ()
            else:
                program = parse_cue_program(decode_cue_text(source_bytes), source_name=source_identity)
                media_paths, program = _cue_media_paths(
                    program,
                    source_directory=resolved_path.parent,
                    root=resolved_root,
                    supported_extensions=supported,
                    embedded=source_kind == "embedded",
                )
                media_frames: dict[str, int] = {}
                for source_ref in program.files:
                    normalized_ref = source_ref.replace("\\", "/").casefold().lstrip("/")
                    matching_paths = [
                        media_path for media_path in media_paths
                        if str(media_path).replace("\\", "/").casefold().endswith(f"/{normalized_ref}")
                    ]
                    if len(matching_paths) != 1:
                        continue
                    media_entry = metadata.get(str(matching_paths[0])) or {}
                    if not isinstance(media_entry, Mapping):
                        continue
                    # A CD image knows its length to the frame (its sectors); any other file, to the second.
                    if isinstance(frames := media_entry.get("cd_image_frames"), int) and not isinstance(frames, bool):
                        media_frames[source_ref] = max(0, frames)
                        continue
                    duration = media_entry.get("duration_seconds")
                    if isinstance(duration, (int, float)) and not isinstance(duration, bool) and math.isfinite(duration):
                        media_frames[source_ref] = max(0, round(float(duration) * 75))
                if media_frames:
                    program = resolve_cue_timeline(program, media_frames=media_frames)
            candidates.append(CueSourceCandidate(
                source_kind=source_kind,
                source_identity=source_identity,
                source_bytes=source_bytes,
                revision_sha256=program.revision_sha256,
                media_paths=media_paths,
                program=program,
                root_id=str(root_id or ""),
            ))
    return tuple(sorted(candidates, key=lambda candidate: (candidate.source_identity.casefold(), candidate.source_kind)))
_SCAN_PARTIAL_ALBUM_PUBLISH_INTERVAL_FILES = 1000
_SCAN_METADATA_PREFETCH_ITEMS = 8
_SCAN_COOPERATIVE_YIELD_INTERVAL_FILES = 5
_SCAN_COOPERATIVE_YIELD_SECONDS = 0.001
_SCAN_COVER_MISSING = object()
_SCAN_FILE_ERROR_PATH_LIMIT = 1024
_SCAN_FILE_ERROR_MESSAGE_LIMIT = 1000
_SCAN_STAGE_TIMINGS_KEY = "scan_stage_timings"


def reset_scan_stage_timings(library_state: dict[str, object]) -> None:
    library_state[_SCAN_STAGE_TIMINGS_KEY] = {}


def start_scan_stage(
    library_state: dict[str, object], stage: str, *, now: float | None = None,
) -> None:
    started_at = time.monotonic() if now is None else now
    timings = library_state.setdefault(_SCAN_STAGE_TIMINGS_KEY, {})
    if not isinstance(timings, dict):
        timings = {}
        library_state[_SCAN_STAGE_TIMINGS_KEY] = timings
    timings[stage] = {"started_monotonic": started_at, "elapsed_seconds": 0.0}


def finish_scan_stage(
    library_state: dict[str, object], stage: str, *, now: float | None = None,
) -> None:
    timings = library_state.get(_SCAN_STAGE_TIMINGS_KEY)
    timing = timings.get(stage) if isinstance(timings, dict) else None
    if not isinstance(timing, dict) or "finished_monotonic" in timing:
        return
    finished_at = time.monotonic() if now is None else now
    timing["finished_monotonic"] = finished_at
    timing["elapsed_seconds"] = max(
        0.0, finished_at - float(timing.get("started_monotonic") or finished_at),
    )


def resolve_scan_stage_elapsed_seconds(
    library_state: dict[str, object], *, now: float | None = None,
) -> dict[str, float]:
    current_time = time.monotonic() if now is None else now
    timings = library_state.get(_SCAN_STAGE_TIMINGS_KEY)
    if not isinstance(timings, dict):
        return {}
    elapsed: dict[str, float] = {}
    for stage, timing in timings.items():
        if not isinstance(timing, dict):
            continue
        started_at = float(timing.get("started_monotonic") or current_time)
        finished_at = timing.get("finished_monotonic")
        elapsed[str(stage)] = max(
            0.0,
            (float(finished_at) if finished_at is not None else current_time) - started_at,
        )
    return elapsed


def _cooperative_scan_yield(processed: int) -> None:
    """Every few files, hand the interpreter to request threads: a short sleep while a request is in flight, else
    a bare switch. A timed sleep lasts about 1.5 ms on Windows: unconditional, it was 49 s of a 160k-file quick
    scan with nobody browsing (measured 2026-12-02)."""
    if processed > 0 and processed % _SCAN_COOPERATIVE_YIELD_INTERVAL_FILES == 0:
        time.sleep(_SCAN_COOPERATIVE_YIELD_SECONDS if foreground_requests.busy() else 0)


def _record_scan_file_error(
    record_file_error: Callable[..., None] | None,
    action: str,
    *,
    path: object,
    error: BaseException,
) -> None:
    if record_file_error is None:
        return
    try:
        record_file_error(
            action,
            path=str(path or '')[:_SCAN_FILE_ERROR_PATH_LIMIT],
            error=str(error)[:_SCAN_FILE_ERROR_MESSAGE_LIMIT],
            error_type=type(error).__name__,
        )
    except Exception:
        # Diagnostics must never interrupt library discovery or indexing.
        return


def _resolve_folder_cover_path(
    *,
    folder: Path,
    entry: dict[str, object],
    image_extensions: set[str],
    folder_cover_cache: dict[str, object],
) -> str | None:
    folder_key = str(folder)
    cached_cover_value = folder_cover_cache.get(folder_key, _SCAN_COVER_MISSING)
    if cached_cover_value is not _SCAN_COVER_MISSING:
        return str(cached_cover_value) if cached_cover_value else None

    cover_value = str(entry.get("cover_path") or "").strip()
    kept_cover = cover_value if cover_value and Path(cover_value).exists() else None
    if kept_cover and not is_scans_fallback(entry):
        folder_cover_cache[folder_key] = kept_cover
        return kept_cover

    cover = find_cover_for_track_folder(folder, image_extensions)
    # Only a picture that came to the album folder replaces a scan in use, never another scan.
    if kept_cover and (cover is None or is_scans_folder(cover.parent)):
        cover = kept_cover
    resolved_cover = str(cover) if cover else None
    folder_cover_cache[folder_key] = resolved_cover
    return resolved_cover


def _apply_cached_local_cover_metadata(
    entry: dict[str, object],
    *,
    cover_metadata_cache: dict[
        str,
        tuple[int | None, int | None, str | None, int | None, int | None],
    ],
    record_file_error: Callable[..., None] | None = None,
    before_opening: Callable[[], object] | None = None,
) -> None:
    cover_value = str(entry.get("cover_path") or "").strip()
    if not cover_value:
        entry["local_cover_width"] = None
        entry["local_cover_height"] = None
        entry["cover_revision"] = None
        entry["cover_validation_path"] = None
        entry["cover_validation_mtime_ns"] = None
        entry["cover_validation_size"] = None
        return

    if cover_value not in cover_metadata_cache:
        cover_path = Path(cover_value)
        try:
            if not cover_path.is_file():
                raise FileNotFoundError(cover_path)
            cover_stat = cover_path.stat()
        except OSError as error:
            _record_scan_file_error(
                record_file_error,
                "Library cover file inspection failed",
                path=cover_path,
                error=error,
            )
            cached_metadata = (None, None, None, None, None)
        else:
            cover_mtime_ns = int(cover_stat.st_mtime_ns)
            cover_size = int(cover_stat.st_size)
            cached_revision = str(entry.get("cover_revision") or "").strip()
            validation_matches = (
                cached_revision
                and str(entry.get("cover_validation_path") or "").strip() == cover_value
                and entry.get("cover_validation_mtime_ns") == cover_mtime_ns
                and entry.get("cover_validation_size") == cover_size
            )
            if validation_matches:
                try:
                    width = int(entry.get("local_cover_width") or 0) or None
                except (TypeError, ValueError):
                    width = None
                try:
                    height = int(entry.get("local_cover_height") or 0) or None
                except (TypeError, ValueError):
                    height = None
                cached_metadata = (
                    width,
                    height,
                    cached_revision,
                    cover_mtime_ns,
                    cover_size,
                )
            else:
                if before_opening is not None:
                    before_opening()
                try:
                    width, height = image_dimensions(cover_path, raise_errors=True)
                except Exception as error:
                    _record_scan_file_error(
                        record_file_error,
                        "Library cover image decode failed",
                        path=cover_path,
                        error=error,
                    )
                    cached_metadata = (
                        None,
                        None,
                        None,
                        cover_mtime_ns,
                        cover_size,
                    )
                else:
                    try:
                        revision = cover_revision_for_path(cover_path)
                    except OSError as error:
                        _record_scan_file_error(
                            record_file_error,
                            "Library cover file inspection failed",
                            path=cover_path,
                            error=error,
                        )
                        cached_metadata = (
                            None,
                            None,
                            None,
                            cover_mtime_ns,
                            cover_size,
                        )
                    else:
                        cached_metadata = (
                            int(width or 0) or None,
                            int(height or 0) or None,
                            revision,
                            cover_mtime_ns,
                            cover_size,
                        )
        cover_metadata_cache[cover_value] = cached_metadata

    (
        entry["local_cover_width"],
        entry["local_cover_height"],
        entry["cover_revision"],
        entry["cover_validation_mtime_ns"],
        entry["cover_validation_size"],
    ) = cover_metadata_cache[cover_value]
    entry["cover_validation_path"] = (
        cover_value
        if entry["cover_validation_mtime_ns"] is not None
        else None
    )


def enrich_library_file_entry(
    entry: dict[str, object],
    *,
    path: Path,
    root_definition: dict[str, object],
    image_extensions: set[str],
    exception_overrides: dict[str, object] | None = None,
    folder_cover_cache: dict[str, object] | None = None,
    cover_metadata_cache: dict[
        str,
        tuple[int | None, int | None, str | None, int | None, int | None],
    ] | None = None,
    record_file_error: Callable[..., None] | None = None,
    before_opening: Callable[[], object] | None = None,
) -> dict[str, object]:
    """Apply the same root, exception, and cover enrichment as a full scan. ``before_opening`` is called before a
    cover whose size is not known is opened."""
    enriched = dict(entry)
    enriched["path"] = str(path)
    enriched["library_root_id"] = str(root_definition.get("id") or "").strip() or None
    enriched["library_root_category"] = library_category_slug(
        root_definition.get("category")
    )
    apply_exception_override(enriched, dict(exception_overrides or {}))
    enriched["cover_path"] = _resolve_folder_cover_path(
        folder=path.parent,
        entry=enriched,
        image_extensions=image_extensions,
        folder_cover_cache=(folder_cover_cache if folder_cover_cache is not None else {}),
    )
    _apply_cached_local_cover_metadata(
        enriched,
        cover_metadata_cache=(
            cover_metadata_cache if cover_metadata_cache is not None else {}
        ),
        record_file_error=record_file_error,
        before_opening=before_opening,
    )
    return enriched


class ScanCancelled(RuntimeError):
    pass


def _file_is_unchanged(existing: dict[str, object] | None, stat: os.stat_result) -> bool:
    return (
        existing is not None
        and existing.get("mtime") == stat.st_mtime
        and existing.get("size") == stat.st_size
    )


def _ordered_scan_metadata_entries(
    library_state: dict[str, object],
    all_file_stats: list[tuple[Path, os.stat_result]],
    previous: dict[str, dict[str, object]],
    *,
    expected_scan_generation: int | None,
    record_file_error: Callable[..., None] | None = None,
    disk_key_for: Callable[[Path], str] = lambda _path: "",
    cue_sheet_folders: frozenset[str] = frozenset(),
) -> Iterator[
    tuple[Path, os.stat_result, dict[str, object] | None, dict[str, object], bool]
]:
    """Read metadata with one sequential reader per disk, yielding in the given order.

    Several readers on one spinning disk thrash its head between files; distinct
    disks are read in parallel instead. An unchanged file is reused, except an
    untagged one in a folder of ``cue_sheet_folders``: read beside its sheet, it
    takes the sheet's album and artist (CUE-ARTIST-01).
    """

    executors: dict[str, ThreadPoolExecutor] = {}
    cue_rereads: set[str] = set()

    def executor_for(path: Path) -> ThreadPoolExecutor:
        key = disk_key_for(path)
        if key not in executors:
            executors[key] = ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="albumhaven-scan-metadata",
            )
        return executors[key]
    pending: deque[
        tuple[
            Path,
            os.stat_result,
            dict[str, object] | None,
            dict[str, object] | None,
            Future[dict[str, object]] | None,
        ]
    ] = deque()
    next_item_index = 0

    def ensure_scan_is_current() -> None:
        if expected_scan_generation is None:
            return
        current_generation = int(library_state.get("scan_generation") or 0)
        if (
            current_generation != expected_scan_generation
            or not library_state.get("scan_in_progress")
        ):
            raise ScanCancelled("Library indexing cancelled")

    def fill_prefetch_window() -> None:
        nonlocal next_item_index
        ensure_scan_is_current()
        while (
            len(pending) < _SCAN_METADATA_PREFETCH_ITEMS * max(1, len(executors))
            and next_item_index < len(all_file_stats)
        ):
            path, stat = all_file_stats[next_item_index]
            next_item_index += 1
            path_str = str(path)
            cached = previous.get(path_str)
            existing = dict(cached) if isinstance(cached, dict) else None
            awaits_cue = (
                existing is not None and str(path.parent) in cue_sheet_folders
                and entry_awaits_cue_album_tags(existing)
            )
            if awaits_cue:
                cue_rereads.add(path_str)
            if (
                _file_is_unchanged(existing, stat) and not schema_upgrade_requires_file_read(existing)
                and not awaits_cue
            ):
                current = existing if file_metadata_schema_is_current(existing) else upgrade_stored_file_entry(existing)
                pending.append((path, stat, existing, dict(current), None))
            else:
                pending.append(
                    (
                        path,
                        stat,
                        existing,
                        None,
                        executor_for(path).submit(read_metadata_for_file, path),
                    )
                )

    completed_normally = False
    try:
        fill_prefetch_window()
        while pending:
            ensure_scan_is_current()
            path, stat, existing, cached_entry, metadata_future = pending.popleft()
            if cached_entry is not None:
                entry = dict(cached_entry)
            else:
                try:
                    entry = dict(metadata_future.result())
                    if _file_is_unchanged(existing, stat):
                        # Only the fields newer reader versions added change, and those the CUE sheet gave.
                        fresh = entry
                        entry = upgrade_stored_file_entry(existing, fresh)
                        if str(path) in cue_rereads:
                            entry = with_cue_album_fields(entry, fresh)
                except Exception as error:
                    _record_scan_file_error(
                        record_file_error,
                        "Library metadata read failed",
                        path=path,
                        error=error,
                    )
                    raise
            yield path, stat, existing, entry, metadata_future is not None
            fill_prefetch_window()
        completed_normally = True
    finally:
        if not completed_normally:
            for _path, _stat, _existing, _entry, future in pending:
                if future is not None:
                    future.cancel()
        for executor in executors.values():
            executor.shutdown(wait=True, cancel_futures=not completed_normally)


# A USB or network disk that resets mid-scan fails reads for a few seconds.
# Retrying keeps one reset from dropping a whole subtree from publication;
# permission and missing-path errors are permanent and are not retried.
_TRANSIENT_DIRECTORY_RETRY_DELAYS_SECONDS = (1.0, 5.0, 15.0)
_PERMANENT_DIRECTORY_ERRORS = (PermissionError, FileNotFoundError, NotADirectoryError)


def _read_directory_entries(current: Path) -> list[os.DirEntry]:
    for delay in (*_TRANSIENT_DIRECTORY_RETRY_DELAYS_SECONDS, None):
        try:
            with os.scandir(current) as iterator:
                return sorted(list(iterator), key=lambda entry: entry.name.casefold())
        except _PERMANENT_DIRECTORY_ERRORS:
            raise
        except OSError:
            if delay is None:
                raise
            time.sleep(delay)
    raise AssertionError("unreachable")


def _iter_scandir_entries(
    root: Path,
    *,
    record_file_error: Callable[..., None] | None = None,
    on_directory: Callable[[Path], None] | None = None,
):
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            entries = _read_directory_entries(current)
        except OSError as error:
            _record_scan_file_error(
                record_file_error,
                "Library directory read failed",
                path=current,
                error=error,
            )
            continue
        if on_directory is not None:
            on_directory(current)
        child_dirs: list[Path] = []
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    if not is_trash_folder(entry.name):
                        child_dirs.append(Path(entry.path))
                else:
                    yield entry
            except OSError as error:
                _record_scan_file_error(
                    record_file_error,
                    "Library directory entry inspection failed",
                    path=getattr(entry, "path", current),
                    error=error,
                )
                continue
        stack.extend(reversed(child_dirs))


def _discover_music_files_with_stats(
    library_state: dict[str, object],
    *,
    roots: list[Path],
    supported_extensions: set[str],
    expected_scan_generation: int | None,
    record_file_error: Callable[..., None] | None = None,
    image_extensions: set[str] | frozenset[str] = frozenset(),
    root_definitions: list[dict[str, object]] | None = None,
    change_check: object | None = None,
    folder_readings: dict[str, object] | None = None,
) -> tuple[list[tuple[Path, os.stat_result]], int, int]:
    """List the roots' music files; show ``change_check`` the times of folders and images it asks about.

    ``folder_readings`` receives, per root, the audio and other files of every folder the walk listed
    (``folder_file_counts``): the same listing, no extra filesystem call."""
    discovered_files: list[tuple[Path, os.stat_result]] = []
    discovered_album_folders: set[Path] = set()
    total_bytes = 0
    cue_source_paths: list[Path] = []

    library_state["scan_phase"] = "discovering"
    library_state["scan_processed"] = 0
    library_state["scan_total"] = 0
    library_state["scan_current_path"] = ""
    library_state["scan_bytes_processed"] = 0
    library_state["scan_total_bytes"] = 0
    library_state["scan_album_folders_processed"] = 0
    library_state["scan_album_folders_total"] = 0

    audio_extensions = {str(extension).casefold() for extension in supported_extensions}
    for root in roots:
        since = None
        if change_check is not None:
            definition = root_definition_for_path(list(root_definitions or []), root) or {}
            since = change_check.changed_since(str(definition.get("id") or ""))
        reading = None
        if folder_readings is not None:
            from music_app.services.folder_file_counts import FolderReading, utc_now

            reading = folder_readings[str(root)] = FolderReading()
            reading_started = utc_now()

        def on_directory(folder: Path, root=root, since=since, reading=reading) -> None:
            if since is not None:
                change_check.note(folder, root, since, folder.stat)
            if reading is not None:
                reading.counts[str(folder)] = (0, 0, utc_now())

        for entry in _iter_scandir_entries(
            root,
            record_file_error=record_file_error,
            on_directory=None if since is None and reading is None else on_directory,
        ):
            if reading is not None and entry.is_file(follow_symlinks=False):
                folder = os.path.dirname(entry.path)
                audio, other, at = reading.counts.get(folder) or (0, 0, utc_now())
                if os.path.splitext(entry.name)[1].casefold() in audio_extensions:
                    audio += 1
                else:
                    other += 1
                reading.counts[folder] = (audio, other, at)
            if expected_scan_generation is not None:
                current_generation = int(library_state.get("scan_generation") or 0)
                scan_still_active = bool(library_state.get("scan_in_progress"))
                if current_generation != expected_scan_generation or not scan_still_active:
                    raise ScanCancelled("Library indexing cancelled")
            path = Path(entry.path)
            if path.suffix.casefold() == ".cue":
                cue_source_paths.append(path)
                continue
            suffix = path.suffix.lower()
            if suffix not in supported_extensions:
                if since is not None and suffix in image_extensions:
                    change_check.note(path, root, since, entry.stat)
                continue
            try:
                stat = entry.stat(follow_symlinks=False)
            except OSError as error:
                _record_scan_file_error(
                    record_file_error,
                    "Library candidate file stat failed",
                    path=path,
                    error=error,
                )
                continue
            discovered_files.append((path, stat))
            total_bytes += int(stat.st_size or 0)
            discovered_album_folders.add(_album_folder_for_track_path(path))
            library_state["scan_total"] = len(discovered_files)
            library_state["scan_current_path"] = str(path)
            library_state["scan_total_bytes"] = total_bytes
            library_state["scan_album_folders_total"] = len(discovered_album_folders)
        if reading is not None:
            reading.replaced[str(root)] = reading_started

    library_state["_cue_source_paths"] = tuple(cue_source_paths)
    return discovered_files, len(discovered_album_folders), total_bytes


EntriesReady = Callable[[str, dict[str, dict[str, dict[str, object]]], bool, frozenset[str]], None]


class _AlbumFolderCompletion:
    """Report each album folder once all of its files are read or reused.

    Files of one album may sit in disc subfolders (Album/CD1, Album/CD2); they
    share the album folder of _album_folder_for_track_path, so a multi-disc
    album is reported once, whole. Each report carries every entry of the
    folder plus the paths whose metadata was read or whose file changed, and a
    root is reported complete exactly once, after its last folder.
    """

    def __init__(self, file_stats, root_id_for_folder: Callable[[Path], str], root_ids, on_ready: EntriesReady):
        self._on_ready = on_ready
        self._root_id_for_folder = root_id_for_folder
        self._remaining_by_folder: dict[Path, int] = {}
        self._remaining_by_root: dict[str, int] = {root_id: 0 for root_id in root_ids}
        self._root_by_folder: dict[Path, str] = {}
        for path, _stat in file_stats:
            folder = _album_folder_for_track_path(path)
            if folder not in self._root_by_folder:
                root_id = root_id_for_folder(folder)
                self._root_by_folder[folder] = root_id
                # Roots count folders: one completes per finished folder.
                self._remaining_by_root[root_id] = self._remaining_by_root.get(root_id, 0) + 1
            self._remaining_by_folder[folder] = self._remaining_by_folder.get(folder, 0) + 1
        self._entries_by_folder: dict[Path, dict[str, dict[str, object]]] = {}
        self._changed_by_folder: dict[Path, set[str]] = {}

    def record(self, path: Path, entry: dict[str, object], changed: bool) -> None:
        folder = _album_folder_for_track_path(path)
        self._entries_by_folder.setdefault(folder, {})[str(path)] = entry
        if changed:
            self._changed_by_folder.setdefault(folder, set()).add(str(path))
        self._remaining_by_folder[folder] -= 1
        if self._remaining_by_folder[folder]:
            return
        root_id = self._root_by_folder[folder]
        self._remaining_by_root[root_id] -= 1
        self._on_ready(
            root_id,
            {str(folder): self._entries_by_folder.pop(folder)},
            self._remaining_by_root[root_id] == 0,
            frozenset(self._changed_by_folder.pop(folder, ())),
        )

    def report_changed(self, entries: dict[str, dict[str, object]]) -> None:
        """Entries a rule over the whole walk changed after their folders were reported (the folder cover rule),
        each folder once with those files as its changed paths."""
        by_folder: dict[Path, dict[str, dict[str, object]]] = {}
        for path, entry in entries.items():
            by_folder.setdefault(_album_folder_for_track_path(Path(path)), {})[path] = entry
        for folder, folder_entries in by_folder.items():
            self._on_ready(self._root_by_folder.get(folder, ""), {str(folder): folder_entries}, False,
                           frozenset(folder_entries))

    def finish(self) -> None:
        # Roots that yielded no files still complete, so their absences publish.
        roots_with_files = set(self._root_by_folder.values())
        for root_id in self._remaining_by_root:
            if root_id not in roots_with_files:
                self._on_ready(root_id, {}, True, frozenset())


def _root_disk_key_lookup(roots: list[Path]) -> Callable[[Path], str]:
    """Map each file to the physical disk of its library root."""
    prefixes = sorted(
        ((os.path.normcase(str(root)).rstrip("\\/") + os.sep, physical_disk_key(root)) for root in roots),
        key=lambda item: len(item[0]), reverse=True,
    )

    def disk_key_for(path: Path) -> str:
        normalized = os.path.normcase(str(path))
        for prefix, disk_key in prefixes:
            if normalized.startswith(prefix):
                return disk_key
        return ""

    return disk_key_for


def _interleave_by_disk(
    file_stats: list[tuple[Path, os.stat_result]], disk_key_for: Callable[[Path], str],
) -> list[tuple[Path, os.stat_result]]:
    """Alternate disks so each disk's reader has work; keep each disk's order."""
    by_disk: dict[str, deque[tuple[Path, os.stat_result]]] = {}
    for item in file_stats:
        by_disk.setdefault(disk_key_for(item[0]), deque()).append(item)
    if len(by_disk) < 2:
        return file_stats
    queues = list(by_disk.values())
    interleaved: list[tuple[Path, os.stat_result]] = []
    while queues:
        queues = [queue for queue in queues if queue]
        for queue in queues:
            interleaved.append(queue.popleft())
    return interleaved


def _album_folder_for_track_path(path: Path) -> Path:
    parent = path.parent
    if parent.parent != parent and _DISC_FOLDER_PATTERN.match(parent.name.strip()):
        return parent.parent
    return parent


def _clamp_fraction(value: float) -> float:
    return min(1.0, max(0.0, float(value or 0.0)))


def _combined_scan_progress_fraction(
    *,
    processed: int,
    total: int,
    bytes_processed: int,
    total_bytes: int,
) -> float:
    file_fraction = _clamp_fraction((processed / total) if total > 0 else 1.0)
    if total_bytes > 0:
        byte_fraction = _clamp_fraction(bytes_processed / total_bytes)
    else:
        byte_fraction = file_fraction
    return _clamp_fraction(
        (_SCAN_PROGRESS_FILE_WEIGHT * file_fraction)
        + (_SCAN_PROGRESS_BYTE_WEIGHT * byte_fraction)
    )


def _estimate_scan_remaining_seconds(
    *,
    elapsed_seconds: float,
    processed: int,
    total: int,
    bytes_processed: int,
    total_bytes: int,
    samples: list[tuple[float, int, int, float]],
    previous_eta_seconds: float,
) -> float:
    if total <= 0 or processed >= total:
        return 0.0
    if elapsed_seconds < _SCAN_ESTIMATE_MIN_ELAPSED_SECONDS or processed < min(total, _SCAN_ESTIMATE_MIN_FILES):
        return 0.0
    if len(samples) < 2:
        return 0.0

    baseline_time, _, _, baseline_progress = samples[0]
    current_time, _, _, current_progress = samples[-1]
    progress_delta = max(0.0, current_progress - baseline_progress)
    elapsed_delta = max(0.0, current_time - baseline_time)
    if progress_delta <= 0.0 or elapsed_delta <= 0.0:
        return 0.0

    throughput = progress_delta / elapsed_delta
    remaining_progress = max(
        0.0,
        1.0 - _combined_scan_progress_fraction(
            processed=processed,
            total=total,
            bytes_processed=bytes_processed,
            total_bytes=total_bytes,
        ),
    )
    if throughput <= 0.0 or remaining_progress <= 0.0:
        return 0.0

    raw_eta = remaining_progress / throughput
    previous_eta = max(0.0, float(previous_eta_seconds or 0.0))
    if previous_eta <= 0.0:
        return raw_eta
    return (previous_eta * (1.0 - _SCAN_ESTIMATE_EMA_BLEND)) + (raw_eta * _SCAN_ESTIMATE_EMA_BLEND)


def _record_scan_progress_metrics(
    library_state: dict[str, object],
    *,
    now: float,
    processed: int,
    total: int,
    bytes_processed: int,
    total_bytes: int,
    album_folders_processed: int,
) -> None:
    started_at = float(library_state.get("scan_started_at") or now)
    elapsed_seconds = max(0.0, now - started_at)
    library_state["scan_elapsed_seconds"] = elapsed_seconds
    library_state["scan_bytes_processed"] = int(bytes_processed)
    library_state["scan_album_folders_processed"] = int(album_folders_processed)

    raw_samples = library_state.get("scan_progress_samples")
    samples = list(raw_samples) if isinstance(raw_samples, list) else []
    last_sample = samples[-1] if samples else None
    if (
        not last_sample
        or processed >= total
        or (now - float(last_sample[0] or 0.0) >= 0.75)
        or (processed - int(last_sample[1] or 0) >= 25)
    ):
        progress_fraction = _combined_scan_progress_fraction(
            processed=processed,
            total=total,
            bytes_processed=bytes_processed,
            total_bytes=total_bytes,
        )
        samples.append((now, processed, bytes_processed, progress_fraction))
        if len(samples) > 18:
            samples = samples[-18:]
        library_state["scan_progress_samples"] = samples

    sample_rate = 0.0
    if len(samples) >= 2:
        baseline_time = float(samples[0][0] or now)
        baseline_processed = int(samples[0][1] or 0)
        sample_elapsed = max(0.0, now - baseline_time)
        sample_delta = max(0, processed - baseline_processed)
        if sample_elapsed > 0.0 and sample_delta > 0:
            sample_rate = sample_delta / sample_elapsed
    if sample_rate <= 0.0 and elapsed_seconds > 0.0 and processed > 0:
        sample_rate = processed / elapsed_seconds

    library_state["scan_files_per_second"] = sample_rate
    library_state["scan_estimated_remaining_seconds"] = _estimate_scan_remaining_seconds(
        elapsed_seconds=elapsed_seconds,
        processed=processed,
        total=total,
        bytes_processed=bytes_processed,
        total_bytes=total_bytes,
        samples=samples,
        previous_eta_seconds=float(library_state.get("scan_estimated_remaining_seconds") or 0.0),
    )


def _publish_partial_scan_albums(
    library_state: dict[str, object],
    updated_file_cache: dict[str, dict[str, object]],
    *,
    published_file_cache: dict[str, dict[str, object]] | None = None,
) -> None:
    separate_release_keys = set(library_state.get("separate_release_keys") or set())
    effective_file_cache = published_file_cache if isinstance(published_file_cache, dict) else updated_file_cache
    library_state["file_cache"] = dict(effective_file_cache)
    publish_library_albums(library_state, build_albums_from_file_cache(effective_file_cache, separate_release_keys))


def _should_publish_partial_scan(*, processed: int, total: int) -> bool:
    processed_count = max(0, int(processed or 0))
    total_count = max(0, int(total or 0))
    if processed_count <= 0 or processed_count >= total_count:
        return False
    if processed_count == _SCAN_FIRST_PARTIAL_ALBUM_PUBLISH_FILES:
        return True
    if processed_count < _SCAN_FIRST_PARTIAL_ALBUM_PUBLISH_FILES:
        return False
    return (
        processed_count - _SCAN_FIRST_PARTIAL_ALBUM_PUBLISH_FILES
    ) % _SCAN_PARTIAL_ALBUM_PUBLISH_INTERVAL_FILES == 0


def scan_library_file_cache(
    library_state: dict[str, object],
    *,
    roots: list[Path],
    supported_extensions: set[str],
    image_extensions: set[str],
    exception_overrides: dict[str, object],
    use_existing_cache: bool = True,
    expected_scan_generation: int | None = None,
    root_definitions: list[dict[str, object]] | None = None,
    publication_state: dict[str, object] | None = None,
    publish_partial_snapshot: Callable[[], None] | None = None,
    record_file_error: Callable[..., None] | None = None,
    on_entries_ready: EntriesReady | None = None,
    folder_readings: dict[str, object] | None = None,
) -> tuple[dict[str, dict[str, object]], float]:
    """Read every root's files; optionally report each completed album folder.

    ``on_entries_ready(root_id, {album_folder: {path: entry}}, root_complete,
    changed_paths)`` fires once per album folder after all of its files are
    read or reused, and with ``root_complete`` once per root. The returned
    cache stays authoritative: finalization still applies cross-folder cover
    rules to it.
    """
    publication_target = publication_state if publication_state is not None else library_state
    start_scan_stage(library_state, "discover")
    all_file_stats, album_folders_total, total_bytes = _discover_music_files_with_stats(
        library_state,
        roots=roots,
        supported_extensions=supported_extensions,
        expected_scan_generation=expected_scan_generation,
        record_file_error=record_file_error,
        image_extensions=image_extensions,
        root_definitions=root_definitions,
        change_check=publication_target.get("cover_inventory_check"),
        folder_readings=folder_readings,
    )
    finish_scan_stage(library_state, "discover")
    start_scan_stage(library_state, "metadata")
    updated_file_cache: dict[str, dict[str, object]] = {}

    library_state["scan_phase"] = "indexing"
    library_state["scan_total"] = len(all_file_stats)
    library_state["scan_processed"] = 0
    library_state["scan_current_path"] = ""
    library_state["scan_elapsed_seconds"] = 0.0
    library_state["scan_estimated_remaining_seconds"] = 0.0
    library_state["scan_files_per_second"] = 0.0
    library_state["scan_bytes_processed"] = 0
    library_state["scan_total_bytes"] = total_bytes
    library_state["scan_album_folders_processed"] = 0
    library_state["scan_album_folders_total"] = album_folders_total
    library_state["scan_progress_samples"] = []

    existing_published_cache = dict(publication_target.get("file_cache") or {})
    previous = existing_published_cache if use_existing_cache else {}
    publish_partial_album_snapshots = not (
        existing_published_cache
        and publication_target.get("albums")
    )
    seen_album_folders: set[Path] = set()
    folder_cover_cache: dict[str, object] = {}
    folder_root_definition_cache: dict[str, dict[str, object] | None] = {}
    cover_metadata_cache: dict[
        str,
        tuple[int | None, int | None, str | None, int | None, int | None],
    ] = {}
    bytes_processed = 0
    started_at = float(library_state.get("scan_started_at") or 0.0)
    if not started_at:
        started_at = time.time()
        library_state["scan_started_at"] = started_at
    library_state["scan_progress_samples"] = [(
        started_at,
        0,
        0,
        _combined_scan_progress_fraction(
            processed=0,
            total=len(all_file_stats),
            bytes_processed=0,
            total_bytes=total_bytes,
        ),
    )]
    configured_root_definitions = list(root_definitions or [])

    def root_id_for(path: Path) -> str:
        root = root_definition_for_path(configured_root_definitions, path)
        return str((root or {}).get("id") or "")

    folder_completion = (
        _AlbumFolderCompletion(
            all_file_stats, root_id_for,
            {root_id for root_id in map(root_id_for, roots) if root_id},
            on_entries_ready,
        )
        if on_entries_ready is not None else None
    )
    disk_key_for = _root_disk_key_lookup(roots)
    ordered_metadata_entries = _ordered_scan_metadata_entries(
        library_state,
        _interleave_by_disk(all_file_stats, disk_key_for),
        previous,
        expected_scan_generation=expected_scan_generation,
        record_file_error=record_file_error,
        disk_key_for=disk_key_for,
        cue_sheet_folders=frozenset(str(sheet.parent) for sheet in library_state.get("_cue_source_paths", ())),
    )
    for index, (path, stat, existing, entry, metadata_was_read) in enumerate(
        ordered_metadata_entries,
        start=1,
    ):
        path_str = str(path)
        track_folder = path.parent
        # A reused file whose stored tags the file-free upgrade repaired publishes like a changed one (a quick
        # scan writes only changed folders); a version-only upgrade does not.
        changed = (
            metadata_was_read or not _file_is_unchanged(existing, stat)
            or (not file_metadata_schema_is_current(existing) and stored_upgrade_changed_tags(existing, entry))
        )
        library_state["scan_current_path"] = path_str
        seen_album_folders.add(_album_folder_for_track_path(path))
        persisted_entry = (
            existing_published_cache.get(path_str)
            if isinstance(existing_published_cache, dict)
            else None
        )

        cover_authority = existing if isinstance(existing, dict) else persisted_entry
        if metadata_was_read and isinstance(cover_authority, dict):
            for key in _REMOTE_COVER_KEYS:
                if key not in entry or entry.get(key) in (None, ""):
                    entry[key] = cover_authority.get(key)
        for held in (existing, persisted_entry):
            if metadata_was_read and isinstance(held, dict) and held.get("kept_loose_album"):
                # No tag of the file says so: the app wrote its album and it stays a loose track.
                entry["kept_loose_album"] = held["kept_loose_album"]
        if (
            isinstance(persisted_entry, dict)
            and type(persisted_entry.get("is_compilation")) is bool
        ):
            entry["is_compilation"] = persisted_entry["is_compilation"]
        track_folder_key = str(track_folder)
        if track_folder_key not in folder_root_definition_cache:
            folder_root_definition_cache[track_folder_key] = root_definition_for_path(
                configured_root_definitions,
                path,
            )
        matched_root = folder_root_definition_cache[track_folder_key]
        if isinstance(matched_root, dict):
            entry = enrich_library_file_entry(
                entry,
                path=path,
                root_definition=matched_root,
                image_extensions=image_extensions,
                exception_overrides=exception_overrides,
                folder_cover_cache=folder_cover_cache,
                cover_metadata_cache=cover_metadata_cache,
                record_file_error=record_file_error,
            )
        else:
            apply_exception_override(entry, exception_overrides)
            entry["cover_path"] = _resolve_folder_cover_path(
                folder=track_folder,
                entry=entry,
                image_extensions=image_extensions,
                folder_cover_cache=folder_cover_cache,
            )
            _apply_cached_local_cover_metadata(
                entry,
                cover_metadata_cache=cover_metadata_cache,
                record_file_error=record_file_error,
            )

        if (metadata_was_read and isinstance(cover_authority, dict)
            and cover_authority.get("cover_selection_origin") in {"user", "automatic"}):
            # File tags cannot replace persisted selection authority. Album
            # source validation repairs legacy selections using this exact
            # path/revision, including when the selected image is missing.
            # A scan nobody chose gives way to the picture just found in the album folder.
            replaced = entry.get("cover_path") and is_scans_fallback(cover_authority) and not is_scans_fallback(entry)
            for key in ("cover_selection_origin", "cover_selection_provenance") if replaced else _LOCAL_COVER_SELECTION_KEYS:
                entry[key] = cover_authority.get(key)
        updated_file_cache[path_str] = entry
        if folder_completion is not None:
            folder_completion.record(path, entry, changed=changed)
        library_state["scan_processed"] = index
        bytes_processed += int(stat.st_size or 0)
        _record_scan_progress_metrics(
            library_state,
            now=time.time(),
            processed=index,
            total=len(all_file_stats),
            bytes_processed=bytes_processed,
            total_bytes=total_bytes,
            album_folders_processed=len(seen_album_folders),
        )
        _cooperative_scan_yield(index)

        if (
            publish_partial_album_snapshots
            and _should_publish_partial_scan(processed=index, total=len(all_file_stats))
        ):
            partial_published_cache = dict(existing_published_cache)
            partial_published_cache.update(updated_file_cache)
            _publish_partial_scan_albums(
                publication_target,
                updated_file_cache,
                published_file_cache=partial_published_cache,
            )
            if publish_partial_snapshot is not None:
                publish_partial_snapshot()

    cover_rule_changes = clear_ambiguous_folder_covers(updated_file_cache, cooperative=True)
    if folder_completion is not None:
        # A file the folder cover rule changed publishes like a changed file: a quick scan writes only these.
        folder_completion.report_changed(cover_rule_changes)
        folder_completion.finish()
    last_scan = time.time()
    library_state["scan_current_path"] = ""
    library_state["scan_elapsed_seconds"] = max(0.0, last_scan - started_at)
    library_state["scan_estimated_remaining_seconds"] = 0.0
    library_state["scan_bytes_processed"] = total_bytes
    library_state["scan_album_folders_processed"] = album_folders_total
    finish_scan_stage(library_state, "metadata")
    cue_source_paths = tuple(library_state.pop("_cue_source_paths", ()))
    cue_candidates: list[CueSourceCandidate] = []
    for root in roots:
        resolved_root = root.resolve(strict=False)
        matched_root = root_definition_for_path(configured_root_definitions, resolved_root)
        root_id = str(matched_root.get("id") or "") if isinstance(matched_root, dict) else ""

        def belongs_to_root(candidate: Path) -> bool:
            try:
                candidate.resolve(strict=False).relative_to(resolved_root)
            except ValueError:
                return False
            return True

        root_paths = [
            *[path for path in cue_source_paths if belongs_to_root(path)],
            *[Path(path) for path in updated_file_cache if belongs_to_root(Path(path))],
        ]
        cue_candidates.extend(discover_cue_sources(
            resolved_root,
            root_paths,
            metadata_by_path=updated_file_cache,
            supported_extensions=supported_extensions,
            root_id=root_id,
            root_is_resolved=True,
        ))
    library_state["_cue_source_candidates"] = tuple(cue_candidates)
    publication_target["_cue_source_candidates"] = tuple(cue_candidates)
    _publish_partial_scan_albums(publication_target, updated_file_cache)
    return updated_file_cache, last_scan
