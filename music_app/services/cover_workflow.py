from __future__ import annotations

import base64
import hashlib
import io
import os
from dataclasses import dataclass
from pathlib import Path
import re
import tempfile
from threading import Lock
from typing import Callable

from music_app.services.cover_mutation import CoverMutationEffect
from music_app.services.ordered_cover_references import OrderedCoverSelectionConflict
from music_app.services.cover_remote_image_downloads import fetch_remote_image
from music_app.services.covers import (
    Image, UNPLANNED_COVER_RESERVE, image_bytes_are_visually_similar, reserve_existing_cover_variant,
)
from music_app.services.file_write_access import clear_read_only_flag, replace_file
from music_app.services.generated_preview_storage import (
    is_generated_cover_artifact,
    is_managed_preview_path,
)
from music_app.services.library_roots import (
    get_library_roots,
    resolve_configured_media_path,
    resolve_media_path_within_roots,
)
from music_app.services.library_watch_suppression import suppress_library_watch_events
from music_app.services.utils import DISC_PART_FOLDER_WORDS


_ALBUM_DISC_MARKER_RE = re.compile(
    rf"(?<![^\W_])(?:{DISC_PART_FOLDER_WORDS})\.?\s*[-_.]?\s*(?P<number>\d{{1,2}})(?![^\W_])",
    re.IGNORECASE,
)
_ALBUM_RELEASE_PART_FOLDER_RE = re.compile(
    rf"^(?:(?:{DISC_PART_FOLDER_WORDS}|lp)\.?\s*[-_.]?\s*"
    r"(?:\d{1,2}|[ivx]{1,4}|one|two|three|four|five|six|seven|eight|nine|ten)"
    r"|bonus\s+(?:disc|tracks?))(?:\s*[-_.]\s*.*)?$",
    re.IGNORECASE,
)
_LOCAL_COVER_SELECTION_LOCKS_GUARD = Lock()
_REVISION_PIECE_BYTES = 1024 * 1024
_LOCAL_COVER_SELECTION_LOCKS: dict[str, tuple[Lock, int]] = {}


@dataclass(frozen=True)
class CoverAlbumContext:
    album_root: Path
    track_paths: set[str]


@dataclass
class LocalCoverPromotion:
    cover_path: Path
    prior_cover_existed: bool
    prior_cover_bytes: bytes | None
    reserve_artifact: Path | None
    promoted_cover_revision: str = ""
    selection_lock_key: str = ""
    selection_lock: Lock | None = None
    other_selection_locks: tuple[tuple[str, Lock], ...] = ()
    prior_cover_atime_ns: int | None = None
    prior_cover_mtime_ns: int | None = None
    prior_reserve_artifacts: frozenset[Path] = frozenset()
    reserve_artifacts: frozenset[Path] = frozenset()
    # A download that is the same artwork as this album file: that file is the cover (owner 2026-12-06).
    matched_existing: bool = False
    wrote_cover: bool = True


def cover_promotion_effect(promotion: LocalCoverPromotion, **selection) -> CoverMutationEffect:
    """Carry exact written bytes and compensation into the adapter boundary."""
    return CoverMutationEffect(
        selection={
            **selection,
            "selected_cover_path": promotion.cover_path,
            "cover_revision": promotion.promoted_cover_revision,
        },
        value=promotion.cover_path,
        rollback=lambda: rollback_local_image_promotion(promotion),
        complete=lambda: complete_local_image_promotion(promotion),
    )


def normalize_music_file_path(config: dict[str, object], raw_path: str) -> Path | None:
    return resolve_configured_media_path(config, raw_path)


def is_disc_like_folder(path: Path) -> bool:
    return bool(_ALBUM_DISC_MARKER_RE.search(path.name or ""))


def restrict_album_root_to_represented_disc(album_root: Path, track_paths: set[str], *, cancel_requested=None) -> Path:
    resolved_album_root = album_root.resolve(strict=False)
    represented_roots: dict[str, Path] = {}
    for raw_path in track_paths:
        if cancel_requested is not None and cancel_requested():
            raise InterruptedError("Local cover context resolution cancelled")
        if not str(raw_path or "").strip():
            continue
        track_root = Path(str(raw_path)).resolve(strict=False).parent
        represented_roots[os.path.normcase(str(track_root))] = track_root
    if len(represented_roots) != 1:
        return resolved_album_root
    track_root = next(iter(represented_roots.values()))
    if (
        track_root == resolved_album_root
        or track_root.parent != resolved_album_root
        or not is_disc_like_folder(track_root)
    ):
        return resolved_album_root
    try:
        has_unrepresented_disc_sibling = False
        for child in resolved_album_root.iterdir():
            if cancel_requested is not None and cancel_requested():
                raise InterruptedError("Local cover context resolution cancelled")
            if child.is_dir() and is_disc_like_folder(child) and child.resolve(strict=False) != track_root:
                has_unrepresented_disc_sibling = True
                break
    except InterruptedError:
        raise
    except OSError:
        return track_root
    return track_root if has_unrepresented_disc_sibling else resolved_album_root


def _is_explicit_release_part_layout(album_root: Path, paths: list[Path]) -> bool:
    child_paths = [path for path in paths if path != album_root]
    return bool(child_paths) and all(
        path.parent == album_root
        and bool(_ALBUM_RELEASE_PART_FOLDER_RE.search(path.name or ""))
        for path in child_paths
    )


def resolve_album_root_from_track_paths(
    config: dict[str, object],
    track_paths: set[str],
    *,
    cancel_requested=None,
) -> Path | None:
    return resolve_album_root_within_roots(
        track_paths, get_library_roots(config), cancel_requested=cancel_requested,
    )


def resolve_album_root_within_roots(
    track_paths: set[str],
    configured_roots: list[dict[str, object]],
    *,
    cancel_requested=None,
) -> Path | None:
    """The album folder holding `track_paths`, under a snapshot of the roots."""
    configured_root_paths = [
        Path(str(root.get("path") or "")).resolve(strict=False)
        for root in configured_roots
        if isinstance(root, dict) and str(root.get("path") or "").strip()
    ]
    resolved_dirs: list[Path] = []
    has_existing_track = False
    for raw_path in track_paths:
        if cancel_requested is not None and cancel_requested():
            raise InterruptedError("Local cover context resolution cancelled")
        raw_text = str(raw_path or "")
        if not raw_text:
            continue
        resolved = resolve_media_path_within_roots(raw_text, configured_root_paths)
        if resolved is None:
            resolved = resolve_media_path_within_roots(
                raw_text,
                configured_root_paths,
                require_file=False,
                require_exists=False,
            )
            if resolved is None or resolved.exists():
                return None
        else:
            has_existing_track = True
        resolved_dirs.append(resolved.parent)
    if not resolved_dirs or not has_existing_track:
        return None
    resolved_album_roots = [path.resolve(strict=False) for path in resolved_dirs]
    enforce_layout_depth = False
    if len(resolved_album_roots) == 1:
        album_root = resolved_album_roots[0]
    else:
        try:
            common_root = Path(os.path.commonpath([str(path) for path in resolved_album_roots])).resolve(strict=False)
        except Exception:
            return None
        unique_album_roots = {
            os.path.normcase(str(path)): path
            for path in resolved_album_roots
        }
        if len(unique_album_roots) == 1:
            album_root = next(iter(unique_album_roots.values()))
        else:
            if not all(_is_path_within(path, common_root) for path in resolved_album_roots):
                return None
            if not _is_explicit_release_part_layout(common_root, resolved_album_roots):
                return None
            album_root = common_root
            enforce_layout_depth = True
    if len(resolved_album_roots) == 1 and is_disc_like_folder(album_root):
        parent_roots = _matching_library_roots(album_root.parent, configured_roots)
        if len(parent_roots) == 1:
            parent_config, parent_root = parent_roots[0]
            parent_depth = len(album_root.parent.relative_to(parent_root).parts)
            if parent_depth == _minimum_album_folder_depth(parent_config):
                album_root = restrict_album_root_to_represented_disc(album_root.parent, track_paths, cancel_requested=cancel_requested)
    if not _is_valid_album_root(
        album_root,
        configured_roots,
        enforce_layout_depth=enforce_layout_depth,
    ):
        return None
    return album_root


def resolve_album_copy_roots(
    album_root: Path,
    track_paths: set[str],
    configured_roots: list[dict[str, object]],
) -> list[Path]:
    """The folders of an album's other copies: track folders that `album_root` does not contain.

    A logical album can hold a copy of its tracks in several library roots; its local art is every
    image in all of them (owner 2026-11-21, Art Zoyd Phase IV). The caller's one root-settings read
    serves every folder and every source it checks.
    """
    primary_root = album_root.resolve(strict=False)
    paths_by_folder: dict[str, set[str]] = {}
    for raw_path in track_paths:
        folder = Path(str(raw_path)).resolve(strict=False).parent
        if not _is_path_within(folder, primary_root):
            paths_by_folder.setdefault(os.path.normcase(str(folder)), set()).add(str(raw_path))
    copy_roots: dict[str, Path] = {}
    for folder_paths in paths_by_folder.values():
        copy_root = resolve_album_root_within_roots(folder_paths, configured_roots)
        if copy_root is not None and not _is_path_within(copy_root, primary_root):
            copy_roots.setdefault(os.path.normcase(str(copy_root)), copy_root)
    return sorted(copy_roots.values(), key=lambda path: os.path.normcase(str(path)))


def album_source_root_for(
    album_root: Path,
    path: Path,
    *,
    track_paths: set[str] | None,
    configured_roots: list[dict[str, object]],
) -> Path | None:
    """The album folder holding `path`: its own folder, else one of its copies' folders."""
    primary_root = restrict_album_root_to_represented_disc(album_root, track_paths or set())
    if _is_path_within(path, primary_root):
        return primary_root
    return next(
        (root for root in resolve_album_copy_roots(album_root, track_paths or set(), configured_roots)
         if _is_path_within(path, root)),
        None,
    )


def resolve_album_context(
    config: dict[str, object],
    album: dict[str, object],
) -> CoverAlbumContext | None:
    track_paths = {
        str(track.get("path") or "")
        for track in album.get("tracks", [])
        if isinstance(track, dict) and str(track.get("path") or "")
    }
    album_root = resolve_album_root_from_track_paths(config, track_paths)
    if album_root is None or not track_paths:
        return None
    return CoverAlbumContext(album_root=album_root, track_paths=track_paths)


def resolve_album_write_root_from_track_paths(
    config: dict[str, object],
    track_paths: set[str],
) -> Path | None:
    configured_roots = get_library_roots(config)
    album_root = resolve_album_root_within_roots(track_paths, configured_roots)
    if album_root is not None or len(track_paths) < 2:
        return album_root
    # Owner (11-09): part folders with any name ("Р§Р°СЃС‚СЊ 1".."Р§Р°СЃС‚СЊ 4") under one album folder: that shared folder
    # is the album folder, as Cover Look Up already lists it, so the art beside the parts can be saved.
    resolved_tracks = {Path(str(path)).resolve(strict=False) for path in track_paths}
    folders = {track.parent for track in resolved_tracks}
    parents = {folder.parent for folder in folders}
    if len(folders) > 1 and len(parents) == 1:
        shared = next(iter(parents))
        if (_is_valid_album_root(shared, configured_roots, enforce_layout_depth=True)
                and holds_only_album_tracks(shared, resolved_tracks, config)):
            return shared
    track_roots = [
        resolve_album_root_within_roots({path}, configured_roots)
        for path in sorted(track_paths)
    ]
    if any(root is None for root in track_roots):
        return None
    return track_roots[0]


def holds_only_album_tracks(folder: Path, track_paths, config) -> bool:
    """Whether every track file below `folder` is one of the album's own tracks.

    Owner (12-07): a folder that several of an album's track folders share is that album's folder only
    when it holds nothing but that album; a folder of other albums' folders never is, and its art is
    theirs. Decided by co-location, never by folder names (owner 11-24). Stops at the first other track.
    `track_paths` are spelled as `folder` is (both resolved, or both unresolved)."""
    own = {os.path.normcase(os.path.normpath(str(path))) for path in track_paths}
    extensions = {str(extension).lower() for extension in config.get("SUPPORTED_EXTENSIONS") or ()}
    extensions |= {os.path.splitext(path)[1].lower() for path in own}
    for directory, _folders, files in os.walk(folder):
        for name in files:
            path = os.path.normcase(os.path.join(directory, name))
            if os.path.splitext(name)[1].lower() in extensions and path not in own:
                return False
    return True


def _is_path_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except Exception:
        return False
    return True


def _matching_library_roots(
    path: Path,
    configured_roots: list[dict[str, object]],
) -> list[tuple[dict[str, object], Path]]:
    matches: list[tuple[dict[str, object], Path]] = []
    for root in configured_roots:
        if not isinstance(root, dict):
            continue
        root_path = Path(str(root.get("path") or "")).resolve(strict=False)
        if _is_path_within(path, root_path):
            matches.append((root, root_path))
    return matches


def _is_valid_album_root(
    album_root: Path,
    configured_roots: list[dict[str, object]],
    *,
    enforce_layout_depth: bool = False,
) -> bool:
    matching_roots = _matching_library_roots(album_root, configured_roots)
    if len(matching_roots) != 1:
        return False
    root, root_path = matching_roots[0]
    try:
        relative_parts = album_root.relative_to(root_path).parts
    except Exception:
        return False
    if not relative_parts:
        return False
    if enforce_layout_depth:
        return len(relative_parts) >= _minimum_album_folder_depth(root)
    return True


def _minimum_album_folder_depth(root: dict[str, object]) -> int:
    layout_mode = str(root.get("layout_mode") or "artist").strip()
    if layout_mode == "album-at-root":
        return 1
    if layout_mode == "genre/artist":
        return 3
    return 2


def shared_disc_parent_folder(disc_root: Path, configured_roots: list[dict[str, object]]) -> Path | None:
    """UI-2 (owner): the album folder beside whose disc folders (Album/cover.jpg next to CD1..CD4) art belongs to
    every disc, for an album that holds only some of those discs; None when `disc_root` is no disc folder or
    its parent is not at album depth for its library layout (an artist folder's art never qualifies)."""
    shared = disc_root.parent
    if is_disc_like_folder(disc_root) and _is_valid_album_root(shared, configured_roots, enforce_layout_depth=True):
        return shared
    return None


def _is_shared_disc_parent_image(
    image: Path,
    disc_root: Path,
    configured_roots: list[dict[str, object]],
) -> bool:
    """Cover Look Up lists art directly in the shared album folder, so Save accepts it too; never a sibling
    disc's art."""
    return image.parent == shared_disc_parent_folder(disc_root, configured_roots)


def _is_in_album_track_folder(
    image: Path, track_paths: set[str], configured_roots: list[dict[str, object]],
) -> bool:
    """Owner (11-09): an image Cover Look Up shows for the album can be used. An album whose tracks span several
    folders (two editions grouped as one album) lists the art of each, so art in any folder holding the album's
    own tracks qualifies, as does art beside its disc folders; always inside the configured library roots."""
    library_roots = tuple(Path(str(root["path"])) for root in configured_roots)
    for raw_path in track_paths:
        if not str(raw_path or "").strip():
            continue
        folder = Path(str(raw_path)).resolve(strict=False).parent
        if not any(_is_path_within(folder, root) for root in library_roots):
            continue
        if is_disc_like_folder(folder):
            if _is_path_within(image, folder) or _is_shared_disc_parent_image(image, folder, configured_roots):
                return True
        elif _is_path_within(image, folder) and _is_valid_album_root(folder, configured_roots, enforce_layout_depth=True):
            return True
    return False


def validate_local_cover_source(
    config: dict[str, object],
    album_root: Path,
    source_path: str,
    *,
    track_paths: set[str] | None = None,
) -> Path:
    """Check one source against one read of the root settings."""
    return validate_local_cover_source_within_roots(
        album_root, source_path, track_paths=track_paths, configured_roots=get_library_roots(config),
    )


def validate_local_cover_sources(
    config: dict[str, object],
    album_root: Path,
    source_paths: list[str],
    *,
    track_paths: set[str] | None = None,
) -> list[Path]:
    """Check every source of one save against one read of the root settings."""
    configured_roots = get_library_roots(config)
    return [
        validate_local_cover_source_within_roots(
            album_root, source_path, track_paths=track_paths, configured_roots=configured_roots,
        )
        for source_path in source_paths
    ]


def validate_local_cover_source_within_roots(
    album_root: Path,
    source_path: str,
    *,
    track_paths: set[str] | None,
    configured_roots: list[dict[str, object]],
) -> Path:
    """Check a source against root settings the caller read once (in a cover mutation, on its own
    connection), so checking every selected source opens no database connection."""
    resolved_album_root = restrict_album_root_to_represented_disc(
        album_root,
        track_paths or set(),
    )
    roots = [Path(str(root["path"])) for root in configured_roots]
    if not any(_is_path_within(resolved_album_root, root) for root in roots):
        raise ValueError("Selected image is outside the configured library roots")
    candidate = Path(str(source_path or "").strip())
    resolved = candidate.resolve(strict=True)
    # The album's own folder is already resolved above; only an image outside it looks for its copies' folders.
    if not _is_path_within(resolved, resolved_album_root) and album_source_root_for(
        album_root, resolved, track_paths=track_paths, configured_roots=configured_roots,
    ) is None:
        if not (_is_shared_disc_parent_image(resolved, resolved_album_root, configured_roots)
                or _is_in_album_track_folder(resolved, track_paths or set(), configured_roots)):
            raise ValueError("Selected image is outside the album folder")
    if not resolved.is_file():
        raise FileNotFoundError("Selected image was not found")
    if is_managed_preview_path(resolved):
        raise ValueError("Selected image is an internal managed preview")
    return resolved


def prepare_pasted_cover_bytes(data_url: str) -> bytes:
    match = re.match(
        r"^data:(image/[a-z0-9.+-]+);base64,(.+)$",
        str(data_url or "").strip(),
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not match:
        raise ValueError("Clipboard image format is invalid.")
    mime_type = str(match.group(1) or "").strip().casefold()
    encoded = re.sub(r"\s+", "", str(match.group(2) or ""))
    try:
        raw_bytes = base64.b64decode(encoded, validate=True)
    except Exception as exc:
        raise ValueError("Clipboard image data could not be decoded.") from exc
    if Image is None:
        if mime_type != "image/jpeg":
            raise ValueError("Clipboard image saving requires Pillow for non-JPEG images.")
        return raw_bytes
    prepared = prepare_remote_cover_bytes_for_authoritative_write(raw_bytes)
    if prepared is None:
        raise ValueError("Clipboard image could not be processed.")
    return prepared


def save_pasted_image_as_authoritative_cover(data_url: str, album_root: Path) -> LocalCoverPromotion:
    """Write a pasted image as cover.jpg; the promotion names any backup it created."""
    promotion = begin_prepared_remote_cover_promotion(album_root, prepare_pasted_cover_bytes(data_url))
    if promotion is None:
        raise ValueError("Clipboard image could not be processed.")
    complete_local_image_promotion(promotion)
    return promotion


def decode_image_bytes(raw_bytes: bytes) -> tuple[object, int, int] | None:
    if Image is None:
        return None
    try:
        img = Image.open(io.BytesIO(raw_bytes))
        img.load()
        width, height = img.size
        return img, int(width or 0), int(height or 0)
    except Exception:
        return None


def prepare_remote_cover_bytes_for_authoritative_write(raw_bytes: bytes) -> bytes | None:
    decoded = decode_image_bytes(raw_bytes)
    if decoded is None:
        return None
    img, _width, _height = decoded
    try:
        converted = img.convert("RGB")
        try:
            encoded = io.BytesIO()
            converted.save(encoded, format="JPEG", quality=95)
            return encoded.getvalue()
        finally:
            try:
                converted.close()
            except Exception:
                pass
    finally:
        try:
            img.close()
        except Exception:
            pass


def write_prepared_remote_cover_bytes(
    album_root: Path,
    prepared_bytes: bytes,
) -> Path | None:
    promotion = begin_prepared_remote_cover_promotion(album_root, prepared_bytes)
    if promotion is None:
        return None
    complete_local_image_promotion(promotion)
    return promotion.cover_path


def write_remote_cover_bytes_as_authoritative_cover(album_root: Path, raw_bytes: bytes) -> Path | None:
    prepared_bytes = prepare_remote_cover_bytes_for_authoritative_write(raw_bytes)
    if prepared_bytes is None:
        return None
    return write_prepared_remote_cover_bytes(album_root, prepared_bytes)


def download_remote_cover_to_folder(
    folder: Path,
    image_url: str,
    user_agent: str,
    *,
    fetch_remote_image_func: Callable[..., object] = fetch_remote_image,
    write_cover_func: Callable[[Path, bytes], Path | None] = write_remote_cover_bytes_as_authoritative_cover,
) -> tuple[Path | None, dict[str, object]]:
    # Private-media writeback boundary: this mutates the user's local album folder.
    detail: dict[str, object] = {
        "source": "manual-remote",
        "url": str(image_url or "").strip(),
        "folder": str(folder),
        "written_path": None,
        "reason": "",
    }
    normalized_url = str(image_url or "").strip()
    if not normalized_url:
        detail["reason"] = "missing_image_url"
        return None, detail
    download = fetch_remote_image_func(
        normalized_url,
        user_agent=user_agent,
        service="manual-remote",
        context=f"manual-cover-download:{folder.name}",
    )
    raw_bytes = getattr(download, "payload", None)
    if not raw_bytes:
        detail["reason"] = "candidate_download_failed"
        return None, detail
    written = write_cover_func(folder, raw_bytes)
    if not written:
        detail["reason"] = "write_returned_no_file"
        return None, detail
    detail["reason"] = "cover_written"
    detail["written_path"] = str(written)
    return written, detail


def write_new_cover_file(album_root: Path, prepared_bytes: bytes, file_name: str) -> Path:
    """Write a downloaded cover under `file_name`, or `stem-2.jpg`..., never over an existing file."""
    stem, suffix = Path(file_name).stem, Path(file_name).suffix
    target = album_root / file_name
    attempt = 2
    while True:
        try:
            with suppress_library_watch_events((target,)):
                target.open("xb").close()  # The name is taken before the bytes are written: two writers never share it.
            break
        except FileExistsError:
            target = album_root / f"{stem}-{attempt}{suffix}"
            attempt += 1
    try:
        _atomic_replace_file_bytes(target, prepared_bytes)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return target


def promote_local_image_to_authoritative_cover(source_path: Path, album_root: Path) -> Path:
    promotion = begin_local_image_promotion(source_path, album_root)
    complete_local_image_promotion(promotion)
    return promotion.cover_path


def _atomic_replace_file_bytes(
    target: Path,
    raw_bytes: bytes,
    *,
    atime_ns: int | None = None,
    mtime_ns: int | None = None,
) -> None:
    with suppress_library_watch_events((target,)):
        target.parent.mkdir(parents=True, exist_ok=True)
        temp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=target.parent,
                prefix=f".{target.name}.",
                suffix=".tmp",
                delete=False,
            ) as temp_file:
                temp_path = Path(temp_file.name)
                temp_file.write(raw_bytes)
                temp_file.flush()
                os.fsync(temp_file.fileno())
            if atime_ns is not None and mtime_ns is not None:
                os.utime(temp_path, ns=(atime_ns, mtime_ns))
            try:
                os.replace(temp_path, target)
            except PermissionError:
                # Only a refused replace pays for the read-only check, so ordinary saves make no extra stat. Then
                # replace_file retries while Windows still refuses for a moment and names the holder if it never lets go.
                clear_read_only_flag(target)
                replace_file(temp_path, target)
            temp_path = None
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)


def begin_local_image_promotion(
    source_path: Path,
    album_root: Path,
    *,
    serialize_selection: bool = False,
    reserved_cover_variant_path=UNPLANNED_COVER_RESERVE,
    chosen_bytes: bytes | None = None,
    select_in_place: bool = False,
) -> LocalCoverPromotion:
    """Promote `source_path`; `chosen_bytes` are what the user clicked, read before this waited for a lock.

    Those also lock the source's folder, whose automatic writer could replace them, in key order with the root's.
    `select_in_place` makes the source itself the cover: nothing is written, copied or renamed (owner 2026-12-06).
    """
    lock_key, selection_lock = "", None
    other_locks: list[tuple[str, Lock]] = []
    if serialize_selection:
        root_key = _local_cover_selection_lock_key(album_root)
        folders = {root_key: album_root}
        if chosen_bytes is not None:
            folders.setdefault(_local_cover_selection_lock_key(source_path.parent), source_path.parent)
        for key in sorted(folders):
            held = _acquire_local_cover_selection_lock(folders[key])
            if key == root_key:
                lock_key, selection_lock = held
            else:
                other_locks.append(held)
    try:
        resolved_source = source_path.resolve(strict=True)
        target = resolved_source if select_in_place else album_root / "cover.jpg"
        prior_cover_existed = target.is_file()
        prior_cover_stat = target.stat() if prior_cover_existed else None
        prior_cover_bytes = target.read_bytes() if prior_cover_existed else None
        if resolved_source == target.resolve(strict=False):
            raw_bytes = target.read_bytes() if chosen_bytes is None else chosen_bytes
            return LocalCoverPromotion(
                other_selection_locks=tuple(other_locks),
                cover_path=target,
                prior_cover_existed=prior_cover_existed,
                prior_cover_bytes=prior_cover_bytes,
                reserve_artifact=None,
                promoted_cover_revision=hashlib.sha256(raw_bytes).hexdigest(),
                selection_lock_key=lock_key,
                selection_lock=selection_lock,
                prior_cover_atime_ns=(
                    prior_cover_stat.st_atime_ns
                    if prior_cover_stat is not None
                    else None
                ),
                prior_cover_mtime_ns=(
                    prior_cover_stat.st_mtime_ns
                    if prior_cover_stat is not None
                    else None
                ),
            )
        raw_bytes = resolved_source.read_bytes() if chosen_bytes is None else chosen_bytes
        promotion = LocalCoverPromotion(
            other_selection_locks=tuple(other_locks),
            cover_path=target,
            prior_cover_existed=prior_cover_existed,
            prior_cover_bytes=prior_cover_bytes,
            reserve_artifact=None,
            promoted_cover_revision=hashlib.sha256(raw_bytes).hexdigest(),
            selection_lock_key=lock_key,
            selection_lock=selection_lock,
            prior_cover_atime_ns=(
                prior_cover_stat.st_atime_ns
                if prior_cover_stat is not None
                else None
            ),
            prior_cover_mtime_ns=(
                prior_cover_stat.st_mtime_ns
                if prior_cover_stat is not None
                else None
            ),
        )
        promotion.reserve_artifact = reserve_existing_cover_variant(
            album_root, raw_bytes, reserved_path=reserved_cover_variant_path,
        )
        _atomic_replace_file_bytes(target, raw_bytes)
    except Exception:
        if "promotion" in locals():
            if promotion.prior_cover_existed:
                current_bytes = (
                    promotion.cover_path.read_bytes()
                    if promotion.cover_path.is_file()
                    else None
                )
                if current_bytes != (promotion.prior_cover_bytes or b""):
                    _atomic_replace_file_bytes(
                        promotion.cover_path,
                        promotion.prior_cover_bytes or b"",
                        atime_ns=promotion.prior_cover_atime_ns,
                        mtime_ns=promotion.prior_cover_mtime_ns,
                    )
            else:
                promotion.cover_path.unlink(missing_ok=True)
            if promotion.reserve_artifact is not None:
                promotion.reserve_artifact.unlink(missing_ok=True)
            complete_local_image_promotion(promotion)
        else:
            if selection_lock is not None:
                _release_local_cover_selection_lock(lock_key, selection_lock)
            for held in reversed(other_locks):
                _release_local_cover_selection_lock(*held)
        raise
    return promotion


def _image_area(raw_bytes: bytes) -> int:
    decoded = decode_image_bytes(raw_bytes)
    if decoded is None:
        return 0
    image, width, height = decoded
    try:
        image.close()
    except Exception:
        pass
    return int(width or 0) * int(height or 0)


def encoded_like(path: Path, prepared_bytes: bytes) -> bytes:
    """The prepared JPEG bytes in the format `path`'s name says, so a file overwritten in place keeps its kind."""
    if Image is None or path.suffix.casefold() in {".jpg", ".jpeg"}:
        return prepared_bytes
    image_format = {".png": "PNG", ".webp": "WEBP"}.get(path.suffix.casefold())
    if image_format is None:
        return prepared_bytes
    with Image.open(io.BytesIO(prepared_bytes)) as image:
        output = io.BytesIO()
        image.save(output, format=image_format)
        return output.getvalue()


def find_matching_local_cover(album_root: Path, prepared_bytes: bytes) -> tuple[Path, bool] | None:
    """The album file holding the same artwork as `prepared_bytes` (any size or compression), and whether the
    download is larger in pixels. Owner 2026-12-06: a save of art the album already has selects that file, and a
    larger copy replaces it in place."""
    if Image is None or not album_root.is_dir():
        return None
    incoming_area = _image_area(prepared_bytes)
    matches: list[tuple[int, Path]] = []
    for path in sorted(album_root.rglob("*"), key=lambda item: os.path.normcase(str(item))):
        if (not path.is_file() or path.suffix.casefold() not in {".jpg", ".jpeg", ".png", ".webp"}
                or is_generated_cover_artifact(path, album_root)):
            continue
        try:
            existing_bytes = path.read_bytes()
        except OSError:
            continue
        if image_bytes_are_visually_similar(existing_bytes, prepared_bytes):
            matches.append((_image_area(existing_bytes), path))
    if not matches:
        return None
    existing_area, path = max(matches, key=lambda match: match[0])
    return path, incoming_area > existing_area


def begin_prepared_remote_cover_promotion(
    album_root: Path,
    prepared_bytes: bytes,
    *,
    serialize_selection: bool = False,
    reserved_cover_variant_path=UNPLANNED_COVER_RESERVE,
    reuse_matching_local: bool = False,
    local_match: tuple[Path, bool] | None = None,
) -> LocalCoverPromotion | None:
    """Write a download as cover.jpg, keeping the previous cover.jpg as a cover-existing-N backup.

    With `reuse_matching_local` (a user's single remote or pasted save), a download that is the same artwork as an
    album file writes no new file: that file becomes the cover, overwritten in place only by a larger copy.
    `local_match` is that match when the caller already looked it up (find_matching_local_cover).
    """
    # Bytes must be produced by prepare_remote_cover_bytes_for_authoritative_write
    # (or the existing JPEG-only no-Pillow paste path) before DB locks are held.
    if not prepared_bytes:
        return None
    if Image is not None:
        decoded = decode_image_bytes(prepared_bytes)
        if decoded is None:
            return None
        prepared_image, _width, _height = decoded
        try:
            prepared_image.close()
        except Exception:
            pass

    lock_key, selection_lock = (
        _acquire_local_cover_selection_lock(album_root)
        if serialize_selection
        else ("", None)
    )
    target = album_root / "cover.jpg"
    promotion: LocalCoverPromotion | None = None
    try:
        match = local_match or (find_matching_local_cover(album_root, prepared_bytes) if reuse_matching_local else None)
        if match is not None:
            target, larger = match
            written_bytes = encoded_like(target, prepared_bytes) if larger else target.read_bytes()
            target_stat = target.stat()
            promotion = LocalCoverPromotion(
                cover_path=target,
                prior_cover_existed=True,
                prior_cover_bytes=target.read_bytes(),
                reserve_artifact=None,
                promoted_cover_revision=hashlib.sha256(written_bytes).hexdigest(),
                selection_lock_key=lock_key,
                selection_lock=selection_lock,
                prior_cover_atime_ns=target_stat.st_atime_ns,
                prior_cover_mtime_ns=target_stat.st_mtime_ns,
                matched_existing=True,
                wrote_cover=larger,
            )
            if larger:
                _atomic_replace_file_bytes(target, written_bytes)
            return promotion
        prior_cover_existed = target.is_file()
        prior_cover_stat = target.stat() if prior_cover_existed else None
        prior_cover_bytes = target.read_bytes() if prior_cover_existed else None
        promotion = LocalCoverPromotion(
            cover_path=target,
            prior_cover_existed=prior_cover_existed,
            prior_cover_bytes=prior_cover_bytes,
            reserve_artifact=None,
            promoted_cover_revision=hashlib.sha256(prepared_bytes).hexdigest(),
            selection_lock_key=lock_key,
            selection_lock=selection_lock,
            prior_cover_atime_ns=(
                prior_cover_stat.st_atime_ns
                if prior_cover_stat is not None
                else None
            ),
            prior_cover_mtime_ns=(
                prior_cover_stat.st_mtime_ns
                if prior_cover_stat is not None
                else None
            ),
        )
        promotion.reserve_artifact = reserve_existing_cover_variant(
            album_root,
            prepared_bytes, reserved_path=reserved_cover_variant_path,
        )
        _atomic_replace_file_bytes(target, prepared_bytes)
    except Exception:
        if promotion is not None:
            rollback_local_image_promotion(promotion)
        elif selection_lock is not None:
            _release_local_cover_selection_lock(lock_key, selection_lock)
        raise
    return promotion


def begin_external_cover_write_promotion(
    album_root: Path,
    *,
    serialize_selection: bool = True,
) -> LocalCoverPromotion:
    lock_key, selection_lock = (
        _acquire_local_cover_selection_lock(album_root)
        if serialize_selection
        else ("", None)
    )
    target = album_root / "cover.jpg"
    try:
        prior_cover_existed = target.is_file()
        prior_cover_stat = target.stat() if prior_cover_existed else None
        return LocalCoverPromotion(
            cover_path=target,
            prior_cover_existed=prior_cover_existed,
            prior_cover_bytes=(target.read_bytes() if prior_cover_existed else None),
            reserve_artifact=None,
            selection_lock_key=lock_key,
            selection_lock=selection_lock,
            prior_cover_atime_ns=(
                prior_cover_stat.st_atime_ns
                if prior_cover_stat is not None
                else None
            ),
            prior_cover_mtime_ns=(
                prior_cover_stat.st_mtime_ns
                if prior_cover_stat is not None
                else None
            ),
            prior_reserve_artifacts=frozenset(
                album_root.glob("cover-existing-*.jpg")
            ),
        )
    except Exception:
        if selection_lock is not None:
            _release_local_cover_selection_lock(lock_key, selection_lock)
        raise


def record_external_cover_write(promotion: LocalCoverPromotion) -> None:
    if promotion.cover_path.is_file():
        promotion.promoted_cover_revision = cover_revision_for_path(
            promotion.cover_path
        )
    new_reserve_artifacts = (
        set(promotion.cover_path.parent.glob("cover-existing-*.jpg"))
        - set(promotion.prior_reserve_artifacts)
    )
    promotion.reserve_artifacts = frozenset(new_reserve_artifacts)
    promotion.reserve_artifact = (
        next(iter(new_reserve_artifacts))
        if len(new_reserve_artifacts) == 1
        else None
    )
    if len(new_reserve_artifacts) > 1:
        raise RuntimeError("Remote cover write created multiple reserve artifacts")


def rollback_local_image_promotion(promotion: LocalCoverPromotion) -> None:
    try:
        current_revision = (
            cover_revision_for_path(promotion.cover_path)
            if promotion.cover_path.is_file()
            else None
        )
        if current_revision == promotion.promoted_cover_revision:
            if promotion.prior_cover_existed:
                if (
                    not promotion.cover_path.is_file()
                    or promotion.cover_path.read_bytes() != (promotion.prior_cover_bytes or b"")
                ):
                    _atomic_replace_file_bytes(
                        promotion.cover_path,
                        promotion.prior_cover_bytes or b"",
                        atime_ns=promotion.prior_cover_atime_ns,
                        mtime_ns=promotion.prior_cover_mtime_ns,
                    )
            else:
                promotion.cover_path.unlink(missing_ok=True)
        reserve_artifacts = set(promotion.reserve_artifacts)
        if promotion.reserve_artifact is not None:
            reserve_artifacts.add(promotion.reserve_artifact)
        for reserve_artifact in reserve_artifacts:
            reserve_artifact.unlink(missing_ok=True)
    finally:
        complete_local_image_promotion(promotion)


def complete_local_image_promotion(promotion: LocalCoverPromotion) -> None:
    selection_lock = promotion.selection_lock
    if selection_lock is None:
        return
    promotion.selection_lock = None
    _release_local_cover_selection_lock(
        promotion.selection_lock_key,
        selection_lock,
    )
    other_locks, promotion.other_selection_locks = promotion.other_selection_locks, ()
    for held in reversed(other_locks):
        _release_local_cover_selection_lock(*held)


def _local_cover_selection_lock_key(album_root: Path) -> str:
    return str(album_root.resolve(strict=False)).casefold()


def _acquire_local_cover_selection_lock(album_root: Path) -> tuple[str, Lock]:
    lock_key = _local_cover_selection_lock_key(album_root)
    with _LOCAL_COVER_SELECTION_LOCKS_GUARD:
        selection_lock, reference_count = _LOCAL_COVER_SELECTION_LOCKS.get(
            lock_key,
            (Lock(), 0),
        )
        _LOCAL_COVER_SELECTION_LOCKS[lock_key] = (
            selection_lock,
            reference_count + 1,
        )
    selection_lock.acquire()
    return lock_key, selection_lock


def _release_local_cover_selection_lock(lock_key: str, selection_lock: Lock) -> None:
    selection_lock.release()
    with _LOCAL_COVER_SELECTION_LOCKS_GUARD:
        registered_lock, reference_count = _LOCAL_COVER_SELECTION_LOCKS.get(
            lock_key,
            (selection_lock, 1),
        )
        if registered_lock is selection_lock and reference_count <= 1:
            _LOCAL_COVER_SELECTION_LOCKS.pop(lock_key, None)
        elif registered_lock is selection_lock:
            _LOCAL_COVER_SELECTION_LOCKS[lock_key] = (
                registered_lock,
                reference_count - 1,
            )


def run_serialized_cover_selection(
    album_root: Path,
    action: Callable[[], object],
    *other_folders: Path,
) -> object:
    """Run a short cover write/persist/apply transaction under the album lock.

    Several folders are locked in key order, before any database lock.
    """
    folders = {_local_cover_selection_lock_key(folder): folder for folder in (album_root, *other_folders)}
    acquired: list[tuple[str, Lock]] = []
    try:
        for key in sorted(folders):
            acquired.append(_acquire_local_cover_selection_lock(folders[key]))
        return action()
    finally:
        for lock_key, selection_lock in reversed(acquired):
            _release_local_cover_selection_lock(lock_key, selection_lock)


def cover_revision_for_path(cover_path: Path) -> str:
    """Return the stable revision of the exact bytes served as the local cover."""
    return cover_revision_and_stamp(cover_path)[0]


def cover_revision_and_stamp(cover_path: Path) -> tuple[str, tuple[int, int]]:
    """The revision, read a piece at a time whatever the file's size, and the (date, size) it was read under."""
    digest = hashlib.sha256()
    with cover_path.open("rb") as file:
        stored = os.fstat(file.fileno())
        while piece := file.read(_REVISION_PIECE_BYTES):
            digest.update(piece)
    return digest.hexdigest(), (stored.st_mtime_ns, stored.st_size)


def prepare_local_cover_image(path: Path, image_dimensions) -> tuple[tuple, str]:
    """Decode before locking and bind its metadata to the exact prepared bytes."""
    revision = cover_revision_for_path(path)
    dimensions = image_dimensions(path)
    if cover_revision_for_path(path) != revision:
        raise OrderedCoverSelectionConflict("The image changed while it was being prepared. Retry the selection.")
    return dimensions, revision


def ranked_local_cover_candidates(
    album_root: Path,
    *,
    image_extensions: set[str],
    image_dimensions,
    is_squareish_cover,
    score_image,
) -> list[Path]:
    candidates = [
        path
        for path in album_root.rglob("*")
        if path.is_file()
        and path.suffix.lower() in image_extensions
        and not is_generated_cover_artifact(path, album_root)
    ]
    return sorted(
        candidates,
        key=lambda path: (
            not is_squareish_cover(*image_dimensions(path)),
            *score_image(path),
        ),
    )


def choose_best_remaining_local_cover(album_root: Path, **options) -> Path | None:
    candidates = ranked_local_cover_candidates(album_root, **options)
    return candidates[0] if candidates else None


def delete_local_cover_effect(*, source_path: Path, active_cover_path: Path | None,
                              prepared_candidates: list[Path],
                              prepared_dimensions: dict[Path, tuple] | None = None,
                              prepared_revisions: dict[Path, str] | None = None) -> CoverMutationEffect:
    """Delete only under the adapter's source/folder protection, with compensation."""
    prior_stat = source_path.stat()
    prior_bytes = source_path.read_bytes()

    def restore():
        _atomic_replace_file_bytes(source_path, prior_bytes,
                                   atime_ns=prior_stat.st_atime_ns, mtime_ns=prior_stat.st_mtime_ns)

    changing_primary = active_cover_path is not None and source_path.resolve() == active_cover_path.resolve()
    next_cover = next((path for path in prepared_candidates
                       if path.resolve() != source_path.resolve() and path.is_file()), None) if changing_primary else None
    revision = cover_revision_for_path(next_cover) if next_cover else None
    if next_cover and prepared_revisions is not None and revision != prepared_revisions.get(next_cover):
        raise OrderedCoverSelectionConflict("The replacement image changed while deletion was prepared. Retry the deletion.")
    width, height = (prepared_dimensions or {}).get(next_cover, (None, None))
    try:
        with suppress_library_watch_events((source_path,)):
            source_path.unlink()
        if not changing_primary:
            return CoverMutationEffect(value=active_cover_path, rollback=restore)
        selection = {
            **({"local_cover_width": width, "local_cover_height": height} if width and height else {}),
            "selected_cover_path": next_cover,
            # Owner 2026-12-06: the next card is selected in place, so it is also the selected source.
            **({"selected_local_cover_source_path": next_cover} if next_cover else {}),
            "cover_revision": revision,
            "cover_selection_origin": "user" if next_cover else None,
            "explicit_selection": next_cover is not None,
            "clear_selection": next_cover is None,
        }
        return CoverMutationEffect(selection=selection, value=next_cover, rollback=restore)
    except BaseException:
        restore()
        raise
@dataclass
class DeletedCoverCopy:
    """A deleted selected image and the app's cover.jpg copy of it, kept until the next selection commits."""
    deleted: dict[Path, bytes]
    next_cover: Path | None


def delete_selected_cover_and_its_copy(
    *,
    album_root: Path,
    source_path: Path,
    copy_path: Path,
    chosen_next: Path | None,
    image_extensions: set[str],
    image_dimensions,
    is_squareish_cover,
    score_image,
) -> DeletedCoverCopy:
    """Owner (2026-11-24): the deleted picture leaves with its copy, so the next selection keeps no backup of it."""
    deleted = {path: path.read_bytes() for path in (source_path, copy_path)}
    with suppress_library_watch_events(tuple(deleted)):
        for path in deleted:
            path.unlink()
    if chosen_next is None or chosen_next in deleted or not chosen_next.is_file():
        chosen_next = choose_best_remaining_local_cover(
            album_root,
            image_extensions=image_extensions,
            image_dimensions=image_dimensions,
            is_squareish_cover=is_squareish_cover,
            score_image=score_image,
        )
    return DeletedCoverCopy(deleted=deleted, next_cover=chosen_next)


def restore_deleted_cover_copy(deleted: DeletedCoverCopy) -> None:
    with suppress_library_watch_events(tuple(deleted.deleted)):
        for path, data in deleted.deleted.items():
            if not path.exists():
                path.write_bytes(data)


def delete_local_cover_and_choose_next(
    *,
    album_root: Path,
    source_path: Path,
    active_cover_path: Path | None,
    image_extensions: set[str],
    image_dimensions,
    is_squareish_cover,
    score_image,
    chosen_next: Path | None = None,
) -> Path | None:
    with suppress_library_watch_events((source_path,)):
        source_path.unlink()
    if not active_cover_path or source_path != active_cover_path:
        return active_cover_path
    if chosen_next is not None and chosen_next != source_path and chosen_next.is_file():
        return chosen_next
    next_source = choose_best_remaining_local_cover(
        album_root,
        image_extensions=image_extensions,
        image_dimensions=image_dimensions,
        is_squareish_cover=is_squareish_cover,
        score_image=score_image,
    )
    return next_source if next_source and next_source.exists() else None
