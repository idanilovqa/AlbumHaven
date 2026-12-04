from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator, Mapping
from pathlib import Path

from music_app.services.covers import image_dimensions, planned_cover_backup_name
from music_app.services.generated_preview_storage import (
    is_generated_cover_artifact,
    is_managed_preview_path,
)
from music_app.services.library import album_to_dict
from music_app.services.library_album_index import library_album_index, merge_file_cache_entries
from music_app.services.cover_workflow import restrict_album_root_to_represented_disc


def _active_cover_state_for_track_paths(
    file_cache: dict[str, object] | None,
    track_paths: set[str],
) -> tuple[Path | None, str | None]:
    normalized_cache = file_cache if isinstance(file_cache, dict) else {}
    for track_path in track_paths:
        entry = normalized_cache.get(track_path)
        cover_value = str(entry.get("cover_path") or "").strip() if isinstance(entry, dict) else ""
        if cover_value:
            revision_value = str(entry.get("cover_revision") or "").strip() or None
            return Path(cover_value), revision_value
    return None, None


def active_cover_path_for_track_paths(
    file_cache: dict[str, object] | None,
    track_paths: set[str],
) -> Path | None:
    active_cover_path, _revision = _active_cover_state_for_track_paths(
        file_cache,
        track_paths,
    )
    return active_cover_path


def _selected_local_cover_source_for_track_paths(
    file_cache: dict[str, object] | None,
    track_paths: set[str],
) -> Path | None:
    normalized_cache = file_cache if isinstance(file_cache, dict) else {}
    for track_path in track_paths:
        entry = normalized_cache.get(track_path)
        source_value = (
            str(entry.get("selected_local_cover_source_path") or "").strip()
            if isinstance(entry, dict)
            else ""
        )
        if source_value:
            return Path(source_value)
    return None


def saved_remote_cover_payload(entry: Mapping[str, object]) -> dict[str, object] | None:
    """The Cover Look Up REMOTE card for a linked remote cover, from its persisted remote_cover_* fields."""
    remote_url = str(entry.get("remote_cover_url") or "").strip()
    if not remote_url:
        return None
    width = int(entry.get("remote_cover_width") or 0)
    height = int(entry.get("remote_cover_height") or 0)
    return {
        "id": f"saved-remote:{hashlib.sha1(remote_url.encode('utf-8', 'ignore')).hexdigest()}",
        "url": remote_url,
        "thumbnail_url": str(entry.get("remote_cover_thumbnail_url") or remote_url),
        "source": str(entry.get("remote_cover_source") or ""),
        "source_label": str(entry.get("remote_cover_source_label") or ""),
        "album_url": str(entry.get("remote_cover_album_url") or ""),
        "width": width,
        "height": height,
        "resolution": f"{width}x{height}" if width > 0 and height > 0 else "Unknown",
    }


def active_remote_cover_for_track_paths(
    file_cache: dict[str, object] | None,
    track_paths: set[str],
) -> dict[str, object] | None:
    normalized_cache = file_cache if isinstance(file_cache, dict) else {}
    for track_path in track_paths:
        entry = normalized_cache.get(track_path)
        if isinstance(entry, dict) and (payload := saved_remote_cover_payload(entry)):
            return payload
    return None


def resolve_authoritative_album_track_paths(
    library_state: dict[str, object],
    selected_track_paths: set[str],
    *,
    album_key: str | None = None,
) -> set[str]:
    """Resolve selected paths to exactly one complete live album inventory."""
    normalized_selected_paths = {
        str(path or "").strip()
        for path in selected_track_paths
        if str(path or "").strip()
    }
    if not normalized_selected_paths:
        raise ValueError("Cover selection requires at least one live track path.")

    def album_track_paths(album: object) -> set[str]:
        return {
            str(getattr(track, "path", "") or "").strip()
            for track in list(getattr(album, "tracks", []) or [])
            if str(getattr(track, "path", "") or "").strip()
        }

    # Only albums holding a selected track can answer; they are read by path.
    candidate_albums = library_album_index(library_state).albums_with_any_track(normalized_selected_paths)
    normalized_album_key = str(album_key or "").strip().casefold()
    if normalized_album_key:
        keyed_albums = [
            album
            for album in candidate_albums
            if str(getattr(album, "key", "") or "").strip().casefold()
            == normalized_album_key
        ]
        if len(keyed_albums) == 1:
            keyed_track_paths = album_track_paths(keyed_albums[0])
            if normalized_selected_paths <= keyed_track_paths:
                return keyed_track_paths

    matching_album_track_sets = [album_track_paths(album) for album in candidate_albums]
    resolved_selected_paths = set().union(*matching_album_track_sets) & normalized_selected_paths

    if resolved_selected_paths != normalized_selected_paths:
        raise ValueError("Every selected track must resolve to the live album inventory.")
    if len(matching_album_track_sets) != 1:
        raise ValueError("Cover selection must resolve to exactly one live album.")
    authoritative_track_paths = matching_album_track_sets[0]
    if not authoritative_track_paths:
        raise ValueError("The selected live album has no track inventory.")
    return authoritative_track_paths


def _iter_local_image_paths(
    album_root: Path, image_extensions: set[str], *, cancel_requested=None, top_level_only: bool = False,
) -> list[Path]:
    paths: list[Path] = []
    pending_directories = [album_root]
    while pending_directories:
        if cancel_requested is not None and cancel_requested():
            raise InterruptedError("Local cover inventory refresh cancelled")
        directory = pending_directories.pop()
        # An unreadable directory is unknown inventory, never an empty gallery.
        with os.scandir(directory) as entries:
            for entry in entries:
                if cancel_requested is not None and cancel_requested():
                    raise InterruptedError("Local cover inventory refresh cancelled")
                if entry.is_dir(follow_symlinks=False):
                    directory_path = Path(entry.path)
                    if not top_level_only and not is_managed_preview_path(directory_path):
                        pending_directories.append(directory_path)
                    continue
                if not entry.is_file() or Path(entry.name).suffix.lower() not in image_extensions:
                    continue
                path = Path(entry.path)
                if not is_managed_preview_path(path) and not is_generated_cover_artifact(path, album_root):
                    paths.append(path)
    return paths


def iter_local_cover_candidates(
    album_root: Path,
    *,
    image_extensions: set[str],
    image_dimensions,
    is_squareish_cover,
    active_cover_path: Path | None,
    cancel_requested=None,
    top_level_only: bool = False,
) -> list[dict[str, object]]:
    candidates: list[dict[str, object]] = []
    for path in _iter_local_image_paths(
        album_root, image_extensions, cancel_requested=cancel_requested, top_level_only=top_level_only,
    ):
        if cancel_requested is not None and cancel_requested():
            raise InterruptedError("Local cover inventory refresh cancelled")
        width, height = image_dimensions(path)
        relative_path = path.relative_to(album_root)
        candidates.append(
            {
                "path": str(path),
                "filename": path.name,
                "relative_path": str(relative_path),
                "sort_relative_path": str(relative_path).casefold(),
                "width": width,
                "height": height,
                "resolution": f"{width}x{height}" if width > 0 and height > 0 else "Unknown",
                "is_squareish": is_squareish_cover(width, height),
                "is_active": bool(active_cover_path and path == active_cover_path),
                "area": width * height if width > 0 and height > 0 else 0,
                "depth": len(relative_path.parts),
            }
        )
    if (
        active_cover_path
        and active_cover_path.suffix.lower() in image_extensions
        and not is_managed_preview_path(active_cover_path)
        and all(str(item["path"]) != str(active_cover_path) for item in candidates)
    ):
        try:
            if active_cover_path.is_file():
                width, height = image_dimensions(active_cover_path)
                candidates.append(
                    {
                        "path": str(active_cover_path),
                        "filename": active_cover_path.name,
                        "relative_path": active_cover_path.name,
                        "sort_relative_path": active_cover_path.name.casefold(),
                        "width": width,
                        "height": height,
                        "resolution": f"{width}x{height}" if width > 0 and height > 0 else "Unknown",
                        "is_squareish": is_squareish_cover(width, height),
                        "is_active": True,
                        "area": width * height if width > 0 and height > 0 else 0,
                        "depth": 0,
                    }
                )
        except OSError:
            pass
    candidates.sort(key=local_cover_candidate_order)
    return candidates


def local_cover_candidate_order(item: Mapping[str, object]) -> tuple[bool, int, int, str]:
    return (
        not bool(item.get("is_squareish")),
        -int(item.get("area") or 0),
        int(item.get("depth") or 0),
        str(item.get("relative_path") or "").casefold(),
    )


def _file_sha256(path: Path, *, cancel_requested=None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as image:
        for chunk in iter(lambda: image.read(1024 * 1024), b""):
            if cancel_requested is not None and cancel_requested():
                raise InterruptedError("Local cover inventory refresh cancelled")
            digest.update(chunk)
    return digest.hexdigest()


def _redundant_generated_cover_backup_paths(
    candidates: list[dict[str, object]],
    selected_source_path: str | None,
) -> set[str]:
    def is_generated_backup(item: Mapping[str, object]) -> bool:
        name = Path(str(item.get("path") or "")).name.casefold()
        suffix = name.removeprefix("cover-existing-").removesuffix(".jpg")
        return name.startswith("cover-existing-") and name.endswith(".jpg") and suffix.isdigit()

    backups = [candidate for candidate in candidates if is_generated_backup(candidate)]
    if not backups:
        return set()

    sizes: dict[str, int] = {}
    digests: dict[str, str] = {}

    def size(item: Mapping[str, object]) -> int:
        path = str(item.get("path") or "")
        if path not in sizes:
            try:
                sizes[path] = Path(path).stat().st_size
            except OSError:
                sizes[path] = -1
        return sizes[path]

    def digest(item: Mapping[str, object]) -> str:
        path = str(item.get("path") or "")
        if path not in digests:
            try:
                digests[path] = str(item.get("sha256") or _file_sha256(Path(path)))
            except OSError:
                digests[path] = ""
        return digests[path]

    backup_sizes = {size(candidate) for candidate in backups}
    ordinary_hashes = {
        digest(candidate)
        for candidate in candidates
        if not is_generated_backup(candidate) and size(candidate) in backup_sizes
    }
    return {
        str(candidate["path"])
        for candidate in candidates
        if is_generated_backup(candidate)
        and not candidate.get("is_active")
        and str(candidate["path"]) != str(selected_source_path or "")
        and digest(candidate) in ordinary_hashes
        and digest(candidate)
    }


def _inventory_cover_backup_name(candidates: list[dict[str, object]], folder: Path) -> str | None:
    """planned_cover_backup_name from an indexed inventory, without reading the album folder."""
    cover_path = folder / "cover.jpg"
    cover = next((item for item in candidates if Path(str(item["path"])) == cover_path), None)
    if cover is None:
        return None
    # The same comparison the save makes (reserve_existing_cover_variant): no backup when another album image
    # holds cover.jpg's bytes. Hashes from the index answer it without touching the folder; only an unhashed
    # file is compared on disk, by size, then bytes.
    digest = cover.get("sha256")
    unhashed = []
    for item in candidates:
        if item is cover:
            continue
        other_digest = item.get("sha256")
        if digest and other_digest:
            if other_digest == digest:
                return None
            continue
        unhashed.append(Path(str(item["path"])))
    if unhashed:
        try:
            cover_size = cover_path.stat().st_size
        except OSError:
            return None
        cover_bytes: bytes | None = None
        for other_path in unhashed:
            try:
                if other_path.stat().st_size != cover_size:
                    continue
                if cover_bytes is None:
                    cover_bytes = cover_path.read_bytes()
                if other_path.read_bytes() == cover_bytes:
                    return None
            except OSError:
                continue
    names = {Path(str(item["path"])).name.casefold() for item in candidates}
    index = 1
    while f"cover-existing-{index}.jpg" in names:
        index += 1
    return f"cover-existing-{index}.jpg"


def _matching_local_cover_sources(
    candidates: list[dict[str, object]], active_path: Path, revision: str | None,
) -> Iterator[str]:
    """Compare content without turning initial duplicate bytes into a saved choice."""
    try:
        size = active_path.stat().st_size
        if not revision:
            revision = _file_sha256(active_path)
    except OSError:
        return
    for item in candidates:
        candidate = Path(str(item["path"]))
        if candidate == active_path:
            continue
        try:
            if candidate.stat().st_size != size:
                continue
            digest = _file_sha256(candidate)
            if digest == revision:
                yield str(candidate)
        except OSError:
            # A file can be removed while the gallery enumerates local media.
            continue


def selected_local_cover_source(
    candidates: list[dict[str, object]], active_path: Path | None, revision: str | None,
) -> str | None:
    """Retain canonical initial identity; only a saved revision identifies a source."""
    if active_path is None:
        return None
    if not revision:
        return str(active_path)
    return next(_matching_local_cover_sources(candidates, active_path, revision), str(active_path))


def _validated_selected_local_cover_source(
    candidates: list[dict[str, object]],
    selected_source_path: Path | None,
    active_cover_revision: str | None,
) -> str | None:
    if selected_source_path is None or not active_cover_revision:
        return None
    selected_key = os.path.normcase(os.path.abspath(str(selected_source_path)))
    candidate = next(
        (
            item
            for item in candidates
            if os.path.normcase(os.path.abspath(str(item.get("path") or ""))) == selected_key
        ),
        None,
    )
    if candidate is None:
        return None
    candidate_path = Path(str(candidate["path"]))
    if not candidate_path.is_file():
        return None
    try:
        candidate_revision = _file_sha256(candidate_path)
    except OSError:
        return None
    return str(candidate["path"]) if candidate_revision == active_cover_revision else None
def _album_folder_file_path(candidates: list[dict[str, object]], folder: Path, filename: str) -> str:
    """A file of the album folder, spelled like the listed files there so its reference matches their cards."""
    listed_folder = next(
        (
            Path(str(item["path"])).parent
            for item in candidates
            if str(item.get("relative_path") or item.get("filename") or "") == Path(str(item["path"])).name
        ),
        folder,
    )
    return str(listed_folder / filename)


def _client_candidate(item: Mapping[str, object]) -> dict[str, object]:
    """A lookup candidate named by fields the cover reference boundary turns into references."""
    candidate = {key: value for key, value in item.items() if key not in {"path", "duplicate_of"}}
    candidate["candidate_cover_path"] = item["path"]
    if item.get("duplicate_of"):
        candidate["duplicate_of_cover_path"] = item["duplicate_of"]
    return candidate


def serialize_cover_gallery_payload(
    *,
    album_root: Path,
    track_paths: set[str],
    file_cache: dict[str, object] | None,
    image_extensions: set[str],
    image_dimensions,
    is_squareish_cover,
    task_payload: dict[str, object] | None = None,
    candidate_snapshot: Mapping[str, object] | None = None,
    include_local: bool = True,
    local_inventory: Mapping[str, object] | None = None,
) -> dict[str, object]:
    active_cover_path, active_cover_revision = _active_cover_state_for_track_paths(
        file_cache,
        track_paths,
    )
    persisted_selected_source = _selected_local_cover_source_for_track_paths(
        file_cache,
        track_paths,
    )
    active_remote_cover = active_remote_cover_for_track_paths(file_cache, track_paths)
    if not include_local:
        return {
            "ok": True,
            "local_inventory_complete": False,
            "remote_cover": active_remote_cover,
            "task": task_payload or None,
            "candidate_snapshot": serialize_cover_candidate_snapshot(candidate_snapshot),
        }
    cover_write_root = album_root
    if local_inventory is None:
        album_root = restrict_album_root_to_represented_disc(album_root, track_paths)
    if local_inventory is not None and not local_inventory.get("available"):
        return {
            "ok": True, "local_inventory_complete": False, "local_inventory_pending": True,
            "local_inventory_error": str(local_inventory.get("error") or ""),
            "remote_cover": active_remote_cover, "task": task_payload or None,
            "candidate_snapshot": serialize_cover_candidate_snapshot(candidate_snapshot),
        }
    local_candidates = [dict(candidate) for candidate in local_inventory.get("candidates", [])] if local_inventory is not None else iter_local_cover_candidates(
        album_root,
        image_extensions=image_extensions,
        image_dimensions=image_dimensions,
        is_squareish_cover=is_squareish_cover,
        active_cover_path=None if active_remote_cover else active_cover_path,
    )
    inventory_candidates = list(local_candidates)
    if local_inventory is not None:
        if active_cover_path and not active_remote_cover and not is_managed_preview_path(active_cover_path) and active_cover_path.suffix.lower() in image_extensions and not any(Path(item["path"]) == active_cover_path for item in local_candidates):
            entry = next((entry for path, entry in (file_cache or {}).items() if path in track_paths and isinstance(entry, dict) and entry.get("cover_path") == str(active_cover_path)), {})
            width, height = (
                (int(entry.get("local_cover_width") or 0), int(entry.get("local_cover_height") or 0))
                if local_inventory.get("complete")
                else (0, 0)
            )
            local_candidates.append({
                "path": str(active_cover_path), "filename": active_cover_path.name,
                "relative_path": active_cover_path.name, "width": width, "height": height,
                "sort_relative_path": active_cover_path.name.casefold(),
                "resolution": f"{width}x{height}" if width > 0 and height > 0 else "Unknown",
                "is_squareish": is_squareish_cover(width, height), "is_active": True,
                "area": width * height, "depth": 0, "sha256": active_cover_revision,
            })
        for candidate in local_candidates:
            candidate["is_active"] = bool(not active_remote_cover and active_cover_path and Path(candidate["path"]) == active_cover_path)
        indexed_active_hash = next((item.get("sha256") for item in local_candidates if item.get("is_active")), None)
        if active_cover_revision and indexed_active_hash and indexed_active_hash != active_cover_revision:
            # The index or the saved revision is stale. The file decides: a revision cover.jpg no longer
            # holds names an earlier picture, never the source of the current one.
            try:
                active_cover_revision = _file_sha256(active_cover_path)
            except OSError:
                pass
        selected_source_path = None if active_remote_cover or not active_cover_path else str(active_cover_path)
        if active_cover_revision and not active_remote_cover:
            selected_source_path = next((str(item["path"]) for item in local_candidates if not item.get("is_active") and item.get("sha256") == active_cover_revision), selected_source_path)
    else:
        selected_source_path = None if active_remote_cover else selected_local_cover_source(
            local_candidates, active_cover_path, active_cover_revision,
        )
    if not active_remote_cover:
        selected_source_path = (
            _validated_selected_local_cover_source(
                local_candidates,
                persisted_selected_source,
                active_cover_revision,
            )
            or selected_source_path
        )
        redundant_backups = _redundant_generated_cover_backup_paths(
            local_candidates,
            selected_source_path,
        )
        local_candidates = [
            candidate for candidate in local_candidates
            if str(candidate["path"]) not in redundant_backups
        ]
        # Owner (2026-11-15, one card per picture): a cover.jpg the app copied from the selected file
        # is not a picture of its own; the selected file's card stays, in place, and is the selection.
        app_copy = next((
            candidate for candidate in local_candidates
            if candidate.get("is_active")
            and Path(str(candidate["path"])).name.casefold() == "cover.jpg"
            and selected_source_path
            and str(candidate["path"]) != str(selected_source_path)
        ), None)
        source = app_copy and next((
            candidate for candidate in local_candidates
            if str(candidate["path"]) == str(selected_source_path)
        ), None)
        if source:
            local_candidates.remove(app_copy)
            source["is_active"] = True
    if active_cover_path and not active_cover_revision and not active_remote_cover:
        if local_inventory is not None:
            active_hash = next((item.get("sha256") for item in local_candidates if item.get("is_active")), None)
            duplicates = {str(item["path"]) for item in local_candidates if active_hash and item.get("sha256") == active_hash and not item.get("is_active")}
        else:
            duplicates = set(_matching_local_cover_sources(local_candidates, active_cover_path, None))
        for candidate in local_candidates:
            if candidate["path"] in duplicates:
                candidate["duplicate_of"] = str(active_cover_path)
    if active_cover_revision and not active_remote_cover:
        for candidate in local_candidates:
            if candidate.get("is_active") or candidate["path"] == selected_source_path:
                candidate["cover_revision"] = active_cover_revision
    cover_backup_name = (
        _inventory_cover_backup_name(inventory_candidates, cover_write_root)
        if local_inventory is not None
        else planned_cover_backup_name(cover_write_root)
    )
    return {
        "ok": True,
        "local_inventory_complete": local_inventory is None or bool(local_inventory.get("complete")),
        "local_inventory_available": True,
        "local_inventory_pending": local_inventory is not None and not bool(local_inventory.get("complete")),
        "local_inventory_error": str(local_inventory.get("error") or "") if local_inventory is not None else "",
        "active_cover_path": str(active_cover_path) if active_cover_path else None,
        "selected_source_cover_path": selected_source_path,
        # What the current cover.jpg becomes when a save replaces it, so a pending save can show final names.
        # Both files leave only as candidate references (cover_jpg_ref, cover_backup_ref).
        "cover_backup_name": cover_backup_name,
        "cover_jpg_cover_path": _album_folder_file_path(local_candidates, cover_write_root, "cover.jpg"),
        "cover_backup_cover_path": (
            _album_folder_file_path(local_candidates, cover_write_root, cover_backup_name)
            if cover_backup_name
            else None
        ),
        "remote_cover": active_remote_cover,
        "local_covers": [
            _client_candidate(item) for item in local_candidates
            if item.get("is_squareish")
            or item.get("is_active")
            or item.get("path") == selected_source_path
        ],
        "other_art": [
            _client_candidate(item) for item in local_candidates
            if not item.get("is_squareish")
            and not item.get("is_active")
            and item.get("path") != selected_source_path
        ],
        "task": task_payload if task_payload else None,
        "candidate_snapshot": serialize_cover_candidate_snapshot(candidate_snapshot),
    }


def serialize_cover_candidate_snapshot(
    candidate_snapshot: Mapping[str, object] | None,
) -> dict[str, object] | None:
    if candidate_snapshot is None:
        return None

    raw_candidates = candidate_snapshot.get("candidates")
    malformed = not isinstance(raw_candidates, list)
    candidates = (
        [dict(candidate) for candidate in raw_candidates if isinstance(candidate, Mapping)]
        if isinstance(raw_candidates, list)
        else []
    )
    automatic_improvement_revision = _nonnegative_int(
        candidate_snapshot.get("automatic_improvement_revision")
    )
    seen_automatic_improvement_revision = _nonnegative_int(
        candidate_snapshot.get("seen_automatic_improvement_revision")
    )
    diagnostic = str(candidate_snapshot.get("diagnostic") or "").strip() or None
    if malformed:
        diagnostic = "malformed_candidate_snapshot"

    payload: dict[str, object] = {
        "candidates": candidates,
        "search_kind": str(candidate_snapshot.get("search_kind") or "").strip() or None,
        "status": str(candidate_snapshot.get("status") or "").strip() or None,
        "revision": _nonnegative_int(candidate_snapshot.get("revision")),
        "best_candidate_id": (
            str(candidate_snapshot.get("best_candidate_id") or "").strip() or None
        ),
        "automatic_improvement_revision": automatic_improvement_revision,
        "seen_automatic_improvement_revision": seen_automatic_improvement_revision,
        "unseen_automatic_improvement": (
            not malformed
            and automatic_improvement_revision > seen_automatic_improvement_revision
        ),
        "diagnostic": diagnostic,
    }
    updated_at = _timestamp_text(candidate_snapshot.get("updated_at"))
    if updated_at:
        payload["updated_at"] = updated_at
    search_generation = str(candidate_snapshot.get("search_generation") or "").strip()
    if search_generation:
        payload["search_generation"] = search_generation
    return payload


def _timestamp_text(value: object) -> str | None:
    isoformat = getattr(value, "isoformat", None)
    text = str(isoformat() if callable(isoformat) else value or "").strip()
    return text or None


def _nonnegative_int(value: object) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def apply_cover_selection_for_tracks(
    *,
    library_state: dict[str, object],
    track_paths: set[str],
    schedule_cache_updates_save,
    find_updated_albums,
    find_problematic_album,
    cover_path: Path | None = None,
    selected_local_cover_source_path: Path | None = None,
    remote_cover_url: str | None = None,
    remote_cover_thumbnail_url: str | None = None,
    remote_cover_source: str | None = None,
    remote_cover_source_label: str | None = None,
    remote_cover_album_url: str | None = None,
    remote_cover_width: int | None = None,
    remote_cover_height: int | None = None,
    cover_revision: str | None = None,
    persist_cache_update: bool = True,
    manual_selection: bool = False,
    local_cover_dimensions: tuple[int | None, int | None] | None = None,
) -> tuple[list[dict[str, object]], dict[str, object] | None]:
    file_cache = library_state.get("file_cache") or {}
    updated_entries: dict[str, dict[str, object]] = {}
    cover_value = str(cover_path) if cover_path else None
    selected_source_value = (
        str(selected_local_cover_source_path)
        if cover_value and selected_local_cover_source_path is not None
        else None
    )
    revision_value = str(cover_revision or "").strip() or None
    remote_url_value = str(remote_cover_url or "").strip() or None
    remote_thumb_value = str(remote_cover_thumbnail_url or "").strip() or None
    remote_source_value = str(remote_cover_source or "").strip() or None
    remote_source_label_value = str(remote_cover_source_label or "").strip() or None
    remote_album_url_value = str(remote_cover_album_url or "").strip() or None
    selection_authority = {
        "cover_selection_origin": "user" if cover_value or remote_url_value else None,
        "cover_selection_provenance": "explicit" if cover_value or remote_url_value else None,
    } if manual_selection else {}
    if manual_selection:
        width, height = local_cover_dimensions if local_cover_dimensions is not None else (image_dimensions(cover_path) if cover_path else (None, None))
        selection_authority.update(local_cover_width=width or None, local_cover_height=height or None)
    for track_path in track_paths:
        entry = file_cache.get(track_path)
        if not isinstance(entry, dict):
            continue
        if (
            entry.get("cover_path") == cover_value
            and (str(entry.get("selected_local_cover_source_path") or "").strip() or None) == selected_source_value
            and all(entry.get(key) == value for key, value in selection_authority.items())
            and (str(entry.get("cover_revision") or "").strip() or None) == revision_value
            and (str(entry.get("remote_cover_url") or "").strip() or None) == remote_url_value
            and (str(entry.get("remote_cover_thumbnail_url") or "").strip() or None) == remote_thumb_value
            and (str(entry.get("remote_cover_source") or "").strip() or None) == remote_source_value
            and (str(entry.get("remote_cover_source_label") or "").strip() or None) == remote_source_label_value
            and (str(entry.get("remote_cover_album_url") or "").strip() or None) == remote_album_url_value
            and int(entry.get("remote_cover_width") or 0) == int(remote_cover_width or 0)
            and int(entry.get("remote_cover_height") or 0) == int(remote_cover_height or 0)
        ):
            continue
        next_entry = dict(entry)
        next_entry.update(selection_authority)
        next_entry["cover_path"] = cover_value
        next_entry["selected_local_cover_source_path"] = selected_source_value
        next_entry["cover_revision"] = revision_value
        next_entry["remote_cover_url"] = remote_url_value
        next_entry["remote_cover_thumbnail_url"] = remote_thumb_value
        next_entry["remote_cover_source"] = remote_source_value
        next_entry["remote_cover_source_label"] = remote_source_label_value
        next_entry["remote_cover_album_url"] = remote_album_url_value
        next_entry["remote_cover_width"] = int(remote_cover_width or 0) or None
        next_entry["remote_cover_height"] = int(remote_cover_height or 0) or None
        updated_entries[track_path] = next_entry

    if not updated_entries:
        return find_updated_albums(track_paths), find_problematic_album(track_paths)

    merge_file_cache_entries(library_state, updated_entries)
    for album in library_album_index(library_state).albums_with_any_track(updated_entries):
        album_tracks = list(getattr(album, "tracks", []) or [])
        for key, value in selection_authority.items():
            setattr(album, key, value)
        setattr(album, "selected_local_cover_source_path", selected_source_value)
        _set_cover_fields(
            album,
            cover_value=cover_value,
            revision_value=revision_value,
            remote_url_value=remote_url_value,
            remote_thumb_value=remote_thumb_value,
            remote_source_value=remote_source_value,
            remote_source_label_value=remote_source_label_value,
            remote_album_url_value=remote_album_url_value,
            remote_cover_width=remote_cover_width,
            remote_cover_height=remote_cover_height,
        )
        for track in album_tracks:
            if str(getattr(track, "path", "") or "") not in updated_entries:
                continue
            if manual_selection:
                track.local_cover_width = selection_authority["local_cover_width"]
                track.local_cover_height = selection_authority["local_cover_height"]
            setattr(track, "selected_local_cover_source_path", selected_source_value)
            _set_cover_fields(
                track,
                cover_value=cover_value,
                revision_value=revision_value,
                remote_url_value=remote_url_value,
                remote_thumb_value=remote_thumb_value,
                remote_source_value=remote_source_value,
                remote_source_label_value=remote_source_label_value,
                remote_album_url_value=remote_album_url_value,
                remote_cover_width=remote_cover_width,
                remote_cover_height=remote_cover_height,
            )
    drop_in_memory_cover_payloads(library_state)

    if persist_cache_update:
        schedule_cache_updates_save(updated_entries)
    return find_updated_albums(track_paths), find_problematic_album(track_paths)


def apply_authoritative_local_cover_fallback(
    *,
    library_state: dict[str, object],
    track_paths: set[str],
    cover_path: Path,
    cover_revision: str,
    selected_local_cover_source_path: Path | None = None,
    local_cover_dimensions: tuple[int | None, int | None] | None = None,
) -> None:
    """Apply the minimal in-memory state required after a committed selection."""
    normalized_paths = {
        str(path or "").strip() for path in track_paths if str(path or "").strip()
    }
    current_file_cache = library_state.get("file_cache")
    if not normalized_paths or not isinstance(current_file_cache, dict):
        raise RuntimeError("Authoritative cover fallback requires the selected track cache.")
    missing_paths = [
        path
        for path in sorted(normalized_paths)
        if not isinstance(current_file_cache.get(path), dict)
    ]
    if missing_paths:
        raise RuntimeError(
            "Authoritative cover fallback could not find every selected track entry."
        )
    matching_albums: list[tuple[object, list[object]]] = []
    for album in library_album_index(library_state).albums_with_any_track(normalized_paths):
        matching_tracks = [
            track
            for track in list(getattr(album, "tracks", []) or [])
            if str(getattr(track, "path", "") or "") in normalized_paths
        ]
        matching_albums.append((album, matching_tracks))
    if len(matching_albums) != 1:
        raise RuntimeError(
            "Authoritative cover fallback must patch exactly one matching album."
        )

    cover_value = str(cover_path)
    revision_value = str(cover_revision or "").strip()
    width, height = local_cover_dimensions if local_cover_dimensions is not None else image_dimensions(cover_path)
    updated_entries: dict[str, dict[str, object]] = {}
    for track_path in normalized_paths:
        entry = dict(current_file_cache[track_path])
        _set_local_cover_fields_on_mapping(
            entry,
            cover_value=cover_value,
            revision_value=revision_value,
            selected_local_cover_source_path=selected_local_cover_source_path,
            local_cover_width=width or None,
            local_cover_height=height or None,
        )
        updated_entries[track_path] = entry
    merge_file_cache_entries(library_state, updated_entries)

    for album, matching_tracks in matching_albums:
        album.cover_selection_origin = "user"
        album.cover_selection_provenance = "explicit"
        album.selected_local_cover_source_path = (
            str(selected_local_cover_source_path)
            if selected_local_cover_source_path is not None
            else None
        )
        album.local_cover_width = width or None
        album.local_cover_height = height or None
        _set_cover_fields(
            album,
            cover_value=cover_value,
            revision_value=revision_value,
            remote_url_value=None,
            remote_thumb_value=None,
            remote_source_value=None,
            remote_source_label_value=None,
            remote_album_url_value=None,
            remote_cover_width=None,
            remote_cover_height=None,
        )
        if (
            str(getattr(album, "cover_path", "") or "") != cover_value
            or str(getattr(album, "cover_revision", "") or "") != revision_value
        ):
            raise RuntimeError("Authoritative cover fallback could not patch a matching album.")
        for track in matching_tracks:
            track.local_cover_width = width or None
            track.local_cover_height = height or None
            track.selected_local_cover_source_path = (
                str(selected_local_cover_source_path)
                if selected_local_cover_source_path is not None
                else None
            )
            _set_cover_fields(
                track,
                cover_value=cover_value,
                revision_value=revision_value,
                remote_url_value=None,
                remote_thumb_value=None,
                remote_source_value=None,
                remote_source_label_value=None,
                remote_album_url_value=None,
                remote_cover_width=None,
                remote_cover_height=None,
            )
            if (
                str(getattr(track, "cover_path", "") or "") != cover_value
                or str(getattr(track, "cover_revision", "") or "") != revision_value
            ):
                raise RuntimeError(
                    "Authoritative cover fallback could not patch a matching track."
                )
    drop_in_memory_cover_payloads(library_state)


def drop_in_memory_cover_payloads(library_state: dict[str, object]) -> None:
    """Drop this state's payloads that show covers. The Postgres projections
    follow the commit (`persist_cover_selection_for_tracks_for_config`)."""
    from music_app.services.problematic_albums import drop_problematic_albums_payload_cache
    from music_app.services.utility_rules import drop_utility_rules_payload_cache

    drop_problematic_albums_payload_cache(library_state)
    drop_utility_rules_payload_cache(library_state)


def _set_local_cover_fields_on_mapping(
    entry: dict[str, object],
    *,
    cover_value: str,
    revision_value: str,
    selected_local_cover_source_path: Path | None,
    local_cover_width: int | None,
    local_cover_height: int | None,
) -> None:
    entry["cover_path"] = cover_value
    entry["cover_revision"] = revision_value
    entry["selected_local_cover_source_path"] = (
        str(selected_local_cover_source_path)
        if selected_local_cover_source_path is not None
        else None
    )
    entry["cover_selection_origin"] = "user"
    entry["cover_selection_provenance"] = "explicit"
    entry["local_cover_width"] = local_cover_width
    entry["local_cover_height"] = local_cover_height
    entry["remote_cover_url"] = None
    entry["remote_cover_thumbnail_url"] = None
    entry["remote_cover_source"] = None
    entry["remote_cover_source_label"] = None
    entry["remote_cover_album_url"] = None
    entry["remote_cover_width"] = None
    entry["remote_cover_height"] = None


def _set_cover_fields(
    media_item,
    *,
    cover_value: str | None,
    revision_value: str | None,
    remote_url_value: str | None,
    remote_thumb_value: str | None,
    remote_source_value: str | None,
    remote_source_label_value: str | None,
    remote_album_url_value: str | None,
    remote_cover_width: int | None,
    remote_cover_height: int | None,
) -> None:
    try:
        setattr(media_item, "cover_path", cover_value)
        setattr(media_item, "cover_revision", revision_value)
        setattr(media_item, "remote_cover_url", remote_url_value)
        setattr(media_item, "remote_cover_thumbnail_url", remote_thumb_value)
        setattr(media_item, "remote_cover_source", remote_source_value)
        setattr(media_item, "remote_cover_source_label", remote_source_label_value)
        setattr(media_item, "remote_cover_album_url", remote_album_url_value)
        setattr(media_item, "remote_cover_width", int(remote_cover_width or 0) or None)
        setattr(media_item, "remote_cover_height", int(remote_cover_height or 0) or None)
    except Exception:
        return


def find_albums_by_track_paths(
    library_state: Mapping[str, object],
    track_paths: set[str],
) -> list[dict[str, object]]:
    """Albums holding any of `track_paths`, read by track path."""
    if not track_paths:
        return []
    return [album_to_dict(album) for album in library_album_index(library_state).albums_with_any_track(track_paths)]
