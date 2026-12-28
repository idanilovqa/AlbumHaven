from __future__ import annotations

from collections.abc import Callable, Set
import logging
import os
from pathlib import Path
import shutil

from music_app.services.app_logging import log_app_event
from music_app.services.cache import persist_moved_album_inventory_for_config
from music_app.services.covers import image_dimensions
from music_app.services.exception_overrides import apply_exception_override, load_exception_overrides
from music_app.services.library_album_index import library_album_index
from music_app.services.library_hydration import find_cover_for_track_folder
from music_app.services.library_roots import (
    get_library_roots,
    library_category_slug,
    root_definition_for_path,
)
from music_app.services.metadata import known_cue_sheets, read_metadata_for_file
from music_app.services.move_planner import build_move_availability_payload
from music_app.services.cue_move_guard import CueMoveDependencyError, validate_cue_bundle_move
from music_app.services.move_tasks import build_move_follow_up, build_move_response
from music_app.services.separate_releases import load_separate_release_keys
from music_app.services.state import invalidate_targeted_library_projections


JsonDict = dict[str, object]
StateDict = dict[str, object]
StateProvider = Callable[[], StateDict]
ProblematicAlbumMatcher = Callable[[set[str]], JsonDict | None]
AlbumFinder = Callable[[set[str]], list[JsonDict]]
AlbumStateRebuilder = Callable[[StateDict, dict[str, JsonDict], dict[str, JsonDict], set[str], set[str]], None]
MoveFollowUpBuilder = Callable[..., JsonDict]
# (state, album key, requested track paths, separate release keys) -> (album, its file entries by path).
SourceAlbumLoader = Callable[[StateDict, str | None, set[str] | None, set[str]], tuple[object | None, dict[str, JsonDict]]]

_REMOTE_COVER_KEYS = (
    "remote_cover_url",
    "remote_cover_thumbnail_url",
    "remote_cover_source",
    "remote_cover_source_label",
    "remote_cover_album_url",
    "remote_cover_width",
    "remote_cover_height",
)


class AlbumMoveError(RuntimeError):
    def __init__(self, message: str, *, status_code: int = 400):
        super().__init__(message)
        self.status_code = int(status_code)


def execute_album_move(
    *,
    action: str,
    album_key: str | None = None,
    requested_track_paths: set[str] | None = None,
    config: dict[str, object],
    logger: logging.Logger,
    get_state: StateProvider,
    rebuild_affected_albums_in_state: AlbumStateRebuilder,
    find_albums_by_track_paths: AlbumFinder,
    find_problematic_album_by_track_paths: ProblematicAlbumMatcher,
    build_follow_up: MoveFollowUpBuilder = build_move_follow_up,
    load_source_album: SourceAlbumLoader | None = None,
) -> JsonDict:
    st = get_state()
    separate_release_keys = set(st.get("separate_release_keys") or load_separate_release_keys(config))
    # One album by key (audit 2026-12-09, H24): the route reads it from Postgres; never every album or file.
    live_album, source_entries = (load_source_album or _state_source_album)(
        st, album_key, requested_track_paths, separate_release_keys,
    )
    if live_album is None:
        raise AlbumMoveError("Album is no longer available for moving", status_code=404)

    availability = build_move_availability_payload(live_album, config)
    action_payload = availability.get("actions", {}).get(action)
    if not isinstance(action_payload, dict):
        raise AlbumMoveError(f"Unsupported move action: {action}")
    if not bool(action_payload.get("available")):
        blocked_reasons = [
            str(reason or "").strip()
            for reason in list(action_payload.get("blocked_reasons") or availability.get("blocked_reasons") or [])
            if str(reason or "").strip()
        ]
        raise AlbumMoveError(blocked_reasons[0] if blocked_reasons else "Move is not currently available", status_code=409)

    source_folder_value = str(availability.get("source_folder") or "").strip()
    destination_folder_value = str(action_payload.get("destination_path") or "").strip()
    if not source_folder_value or not destination_folder_value:
        raise AlbumMoveError("Move planning did not produce one concrete source and destination", status_code=409)

    source_folder = Path(source_folder_value).resolve(strict=False)
    destination_folder = Path(destination_folder_value).resolve(strict=False)
    old_track_paths = _album_track_paths(live_album)
    track_path_map = _build_track_path_map(old_track_paths, source_folder, destination_folder)

    source_root_id, destination_root_id = _validate_move_request(
        config=config,
        source_folder=source_folder,
        destination_folder=destination_folder,
        destination_category=str(action_payload.get("target_category") or "").strip(),
    )

    previous_album_count = len(st.get("albums") or ())

    try:
        if _folder_may_hold_cue_programs(
            source_folder, old_track_paths, source_entries,
            {str(extension).lower() for extension in config.get("SUPPORTED_EXTENSIONS") or ()},
        ):
            validate_cue_bundle_move(config, source_folder)
    except CueMoveDependencyError as error:
        raise AlbumMoveError(str(error), status_code=409) from error

    try:
        destination_folder.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source_folder), str(destination_folder))
    except Exception as exc:
        raise AlbumMoveError(f"Failed to move album folder: {exc}", status_code=500) from exc

    album_track_paths = set(track_path_map.values())
    # The folder's other songs, such as one kept out of the album, moved with it: their records take the new paths
    # here. On another drive no later scan could tell that they are the same files.
    other_songs = _other_moved_songs(
        source_folder, destination_folder, album_track_paths,
        {str(extension).lower() for extension in config.get("SUPPORTED_EXTENSIONS") or ()},
    )
    track_path_map.update(other_songs)

    try:
        updated_file_cache, new_track_paths = _refresh_cache_after_move(
            config=config,
            previous_file_cache=source_entries,
            track_path_map=track_path_map,
            optional_paths=set(other_songs.values()),
        )
    except Exception as exc:
        raise AlbumMoveError(
            f"Album folder moved but cache refresh failed: {exc}",
            status_code=500,
        ) from exc

    st["separate_release_keys"] = separate_release_keys
    if _replace_mirrored_entries(st, removed_paths=set(track_path_map), entries=updated_file_cache):
        # The in-memory mirror held the album: rebuild it there by key.
        rebuild_affected_albums_in_state(
            st,
            source_entries,
            st["file_cache"],
            set(track_path_map) | new_track_paths,
            separate_release_keys,
        )
    # Publish only the moved album. Relations stay stale until the queued
    # gallery refresh rebuilds them in the background.
    try:
        persisted = persist_moved_album_inventory_for_config(
            config,
            root_id=destination_root_id,
            active_file_entries={path: updated_file_cache[path] for path in new_track_paths},
            moves=(
                {
                    "source_path": str(source_folder),
                    "destination_path": str(destination_folder),
                    "source_root_id": source_root_id,
                    "destination_root_id": destination_root_id,
                    "is_directory": True,
                },
            ),
        )
    except Exception as exc:
        raise AlbumMoveError(
            f"Album folder moved but library publication failed: {exc}",
            status_code=500,
        ) from exc
    invalidate_targeted_library_projections(
        st,
        config,
        revision=int(persisted.get("inventory_mutation_revision") or 0),
        affected_album_keys=tuple(persisted.get("affected_album_keys") or ()),
    )

    follow_up = build_follow_up(
        album_track_paths,
        find_albums_by_track_paths=find_albums_by_track_paths,
        find_problematic_album_by_track_paths=find_problematic_album_by_track_paths,
    )
    log_app_event(
        config,
        logger,
        "Album moved",
        level="info",
        move_action=action,
        source_folder=str(source_folder),
        destination_folder=str(destination_folder),
        moved_track_count=len(album_track_paths),
        previous_album_count=previous_album_count,
        updated_album_count=len(list(follow_up.get("updated_albums") or [])),
    )
    return build_move_response(
        action=action,
        source_folder=str(source_folder),
        destination_folder=str(destination_folder),
        moved_track_paths=album_track_paths,
        follow_up=follow_up,
    )


def _validate_move_request(
    *,
    config: dict[str, object],
    source_folder: Path,
    destination_folder: Path,
    destination_category: str,
) -> tuple[str, str]:
    if not source_folder.exists() or not source_folder.is_dir():
        raise AlbumMoveError("Album source folder is no longer available", status_code=409)
    matched_source_root = root_definition_for_path(get_library_roots(config), source_folder)
    if not isinstance(matched_source_root, dict) or library_category_slug(matched_source_root.get("category")) != "new_arrivals":
        raise AlbumMoveError("Album source folder is outside the configured New Arrivals roots", status_code=409)
    if source_folder == destination_folder:
        raise AlbumMoveError("Album is already in that destination", status_code=409)
    if destination_folder.exists():
        raise AlbumMoveError("Destination folder already exists", status_code=409)

    matched_root = root_definition_for_path(get_library_roots(config), destination_folder)
    if not isinstance(matched_root, dict):
        raise AlbumMoveError("Destination folder is outside the configured library roots", status_code=409)
    matched_category = library_category_slug(matched_root.get("category"))
    if matched_category != destination_category:
        raise AlbumMoveError("Move planner destination no longer matches the configured library roots", status_code=409)
    return str(matched_source_root.get("id") or ""), str(matched_root.get("id") or "")


def _state_source_album(
    st: StateDict,
    album_key: str | None,
    requested_track_paths: set[str] | None,
    _separate_release_keys: set[str],
) -> tuple[object | None, dict[str, JsonDict]]:
    """The album and its entries from the published in-memory library, by key through its index."""
    index = library_album_index(st)
    normalized_key = str(album_key or "").strip()
    if normalized_key:
        matching_albums = index.albums_with_keys((normalized_key,))
        if len(matching_albums) > 1:
            raise AlbumMoveError(
                "Album no longer resolves to one concrete source folder",
                status_code=409,
            )
        album = matching_albums[0] if matching_albums else None
    else:
        requested = set(requested_track_paths or ())
        album = None
        for candidate in index.albums_with_any_track(requested):
            album_track_paths = _album_track_paths(candidate)
            if album_track_paths == requested:
                album = candidate
                break
            if requested and requested <= album_track_paths:
                album = candidate
    file_cache = st.get("file_cache") or {}
    entries = {path: file_cache[path] for path in _album_track_paths(album) if path in file_cache} if album else {}
    return album, entries


def _replace_mirrored_entries(st: StateDict, *, removed_paths: set[str], entries: dict[str, JsonDict]) -> bool:
    """Swap the moved album's entries in the in-memory mirror when it holds them. Readers iterate the cache
    without a lock, so the keys change on a new mapping that is then published (as `merge_file_cache_entries`)."""
    file_cache = st.get("file_cache")
    if not isinstance(file_cache, dict) or not any(path in file_cache for path in removed_paths):
        return False
    updated = {**file_cache, **entries}
    for path in removed_paths - entries.keys():
        updated.pop(path, None)
    st["file_cache"] = updated
    return True


def _folder_may_hold_cue_programs(
    source_folder: Path,
    album_track_paths: set[str],
    file_cache: dict[str, JsonDict],
    audio_extensions: set[str],
) -> bool:
    """Whether the folder can hold a CUE program the database knows: a .cue sheet, an album track with an
    embedded sheet, or an audio file that is not one of the album's tracks (its sheet is not known here).
    Only then does the move ask the database which programs it would carry."""
    if any(isinstance(entry := file_cache.get(path), dict) and entry.get("embedded_cue") for path in album_track_paths):
        return True
    album_files = {os.path.normcase(os.path.normpath(path)) for path in album_track_paths}

    def unreadable(error: OSError) -> None:
        raise error

    try:
        for folder, _subfolders, names in os.walk(source_folder, onerror=unreadable):
            for name in names:
                suffix = os.path.splitext(name)[1].lower()
                if suffix == ".cue" or (
                    suffix in audio_extensions
                    and os.path.normcase(os.path.join(folder, name)) not in album_files
                ):
                    return True
    except OSError:
        return True
    return False


def _album_track_paths(album) -> set[str]:
    return {
        str(getattr(track, "path", "") or "")
        for track in getattr(album, "tracks", []) or []
        if str(getattr(track, "path", "") or "")
    }


def _build_track_path_map(
    old_track_paths: set[str],
    source_folder: Path,
    destination_folder: Path,
) -> dict[str, str]:
    path_map: dict[str, str] = {}
    for raw_path in old_track_paths:
        old_path = Path(raw_path).resolve(strict=False)
        try:
            relative_path = old_path.relative_to(source_folder)
        except Exception as exc:
            raise AlbumMoveError(
                f"Track path no longer matches the planned source folder: {raw_path}",
                status_code=409,
            ) from exc
        path_map[str(old_path)] = str((destination_folder / relative_path).resolve(strict=False))
    return path_map


def _other_moved_songs(
    source_folder: Path, destination_folder: Path, album_track_paths: set[str], audio_extensions: set[str],
) -> dict[str, str]:
    """Old to new path of the moved folder's audio files outside the album; a folder that cannot be listed gives none."""
    return {
        str(source_folder / path.relative_to(destination_folder)): str(path)
        for folder, _subfolders, names in os.walk(destination_folder)
        for path in (Path(folder, name) for name in names)
        if path.suffix.lower() in audio_extensions and str(path) not in album_track_paths
    }


def _refresh_cache_after_move(
    *,
    config: dict[str, object],
    previous_file_cache: dict[str, JsonDict],
    track_path_map: dict[str, str],
    optional_paths: Set[str] = frozenset(),
) -> tuple[dict[str, JsonDict], set[str]]:
    """The moved files as read at their new paths. One of `optional_paths` that cannot be read is left out: the
    album has moved already, and the watcher or a scan reads that file later."""
    updated_file_cache = dict(previous_file_cache)  # the moved album's entries only
    roots = get_library_roots(config)
    exception_overrides = load_exception_overrides(config)
    image_extensions = set(config["IMAGE_EXTENSIONS"])
    new_track_paths: set[str] = set()
    covers_by_folder: dict[Path, Path | None] = {}
    # Each destination folder is listed once: its CUE sheets fill an image file's missing album tags
    # and its images give the cover, so neither is listed again per moved track.
    listings: dict[str, tuple[Path, ...]] = {}

    for old_path, new_path in track_path_map.items():
        previous_entry = previous_file_cache.get(old_path)
        updated_file_cache.pop(old_path, None)

        new_track = Path(new_path)
        if not new_track.exists():
            if new_path in optional_paths:
                continue
            raise AlbumMoveError(f"Moved track is missing from the destination: {new_path}", status_code=500)

        folder_key = str(new_track.parent)
        if folder_key not in listings:
            try:
                listings[folder_key] = tuple(new_track.parent.iterdir())
            except OSError:
                listings[folder_key] = ()
        try:
            with known_cue_sheets(listings):
                refreshed_entry = read_metadata_for_file(new_track)
        except Exception:
            if new_path in optional_paths:
                continue
            raise
        if isinstance(previous_entry, dict):
            for key in _REMOTE_COVER_KEYS:
                if refreshed_entry.get(key) in (None, ""):
                    refreshed_entry[key] = previous_entry.get(key)

        matched_root = root_definition_for_path(roots, new_track)
        if isinstance(matched_root, dict):
            refreshed_entry["library_root_id"] = str(matched_root.get("id") or "").strip() or None
            refreshed_entry["library_root_category"] = library_category_slug(matched_root.get("category"))

        apply_exception_override(refreshed_entry, exception_overrides)
        if new_track.parent not in covers_by_folder:
            covers_by_folder[new_track.parent] = find_cover_for_track_folder(
                new_track.parent, image_extensions, listing=listings[folder_key],
            )
        cover_path = covers_by_folder[new_track.parent]
        refreshed_entry["cover_path"] = str(cover_path) if cover_path else None
        if cover_path is not None and cover_path.exists():
            width, height = image_dimensions(cover_path)
            refreshed_entry["local_cover_width"] = int(width or 0) or None
            refreshed_entry["local_cover_height"] = int(height or 0) or None
        else:
            refreshed_entry["local_cover_width"] = None
            refreshed_entry["local_cover_height"] = None

        updated_file_cache[str(new_track)] = refreshed_entry
        new_track_paths.add(str(new_track))

    return updated_file_cache, new_track_paths
