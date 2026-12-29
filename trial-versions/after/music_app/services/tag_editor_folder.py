from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from itertools import chain
from pathlib import Path

from music_app.services.cover_workflow import (
    _is_explicit_release_part_layout,
    resolve_album_root_from_track_paths,
)
from music_app.services.edited_songs import file_number, shown_file_mark
from music_app.services.library_roots import configured_library_root_paths_snapshot
from music_app.services.metadata import read_editable_tag_values
from music_app.services.storage_devices import file_identity


_EDITABLE_PHYSICAL_FIELDS = {
    "album",
    "album_artist",
    "artist",
    "title",
    "genre",
    "year",
    "track_number",
    "disc_number",
    "total_discs",
    "disc_subtitle",
    "edition",
    "album_rating",
}
_MAX_FOLDER_FILES = 500
_NATURAL_PART = re.compile(r"(\d+)")


def _natural_path_key(path: Path, root: Path) -> tuple[tuple[int, object], ...]:
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part.casefold())
        for component in path.relative_to(root).parts
        for part in _NATURAL_PART.split(component)
    )


_LEADING_DISC_FOLDER = re.compile(r"^\s*(?:cd|disc|disk)\s*[-_.]?\s*\d{1,2}(?![0-9])", re.IGNORECASE)
_DISC_NUMBER = re.compile(r"(?<![A-Za-z0-9])(?:cd|disc|disk)\s*[-_.]?\s*(\d{1,2})(?![A-Za-z0-9])", re.IGNORECASE)


def _disc_order_key(path: Path, root: Path) -> tuple[object, ...]:
    """CD1 files first, then CD2 and so on, whatever the disc folders are called."""
    disc = 0
    for component in path.relative_to(root).parent.parts:
        match = _DISC_NUMBER.search(component)
        if match:
            disc = int(match.group(1))
            break
    return (disc, _natural_path_key(path, root))


def _is_within_any_root(path: Path, roots: Collection[Path]) -> bool:
    return any(path.is_relative_to(root.resolve(strict=False)) for root in roots)


def load_tag_editor_folder_files(
    config: Mapping[str, object],
    source_path: str,
    *,
    indexed_paths: Collection[str],
    paths_only: bool = False,
) -> dict[str, object]:
    normalized_source = str(source_path or "").strip()
    indexed_keys = {str(Path(value).resolve(strict=False)).casefold() for value in indexed_paths}
    source = Path(normalized_source).resolve(strict=True)
    if not source.is_file() or str(source).casefold() not in indexed_keys:
        raise ValueError("The selected source file is not in this editor.")

    roots = configured_library_root_paths_snapshot(dict(config))
    if not roots or not _is_within_any_root(source, roots):
        raise ValueError("The selected source folder is outside the active library.")

    supported = {
        str(extension).casefold()
        for extension in config.get("SUPPORTED_EXTENSIONS", ())
        if str(extension).strip()
    }
    resolved_album_root = (
        resolve_album_root_from_track_paths(
            dict(config),
            {str(path) for path in indexed_paths},
        )
        if len(indexed_keys) > 1
        else None
    )
    folder = resolved_album_root or source.parent
    entries = folder.rglob("*") if resolved_album_root is not None else folder.iterdir()
    release_root = folder.parent
    resolved_roots = {root.resolve(strict=False) for root in roots}
    if (
        _is_explicit_release_part_layout(release_root, [folder])
        and _is_within_any_root(release_root, roots)
        and release_root not in resolved_roots
    ):
        children = list(release_root.iterdir())
        discs = {child.resolve(strict=True) for child in children if child.is_dir()
                 and _is_explicit_release_part_layout(release_root, [child])
                 and _is_explicit_release_part_layout(release_root, [child.resolve(strict=True)])}
        if len(discs) > 1 and folder in discs:
            folder = release_root
            # The explicit folder action may add sibling discs; artwork stays
            # scoped to represented tracks. Do not traverse other release folders.
            entries = chain((child for child in children if child.is_file()),
                            *(disc.rglob("*") for disc in discs))
    # REC-005: a folder named as a disc (CD1, Disc 2, "CD2 - Bonus", ...) loads its whole album folder.
    # An album folder that only ends with a disc marker ("First Album CD1") stays a release of its own.
    if (
        folder.parent == release_root
        and _LEADING_DISC_FOLDER.match(folder.name)
        and release_root not in resolved_roots
        and _is_within_any_root(release_root, roots)
    ):
        folder = release_root
        entries = folder.rglob("*")
    # Stop at the audio-file cap instead of resolving the whole folder first.
    candidates: list[Path] = []
    for entry in entries:
        if not (entry.is_file() and entry.suffix.casefold() in supported):
            continue
        candidate = entry.resolve(strict=True)
        if not (candidate.is_relative_to(folder) and _is_within_any_root(candidate, roots)):
            continue
        candidates.append(candidate)
        if len(candidates) > _MAX_FOLDER_FILES:
            raise ValueError("The selected folder contains too many audio files.")
    candidates.sort(key=lambda path: _disc_order_key(path, folder))
    if paths_only:
        return {"folder_path": str(folder), "paths": [str(candidate) for candidate in candidates]}

    tracks: list[dict[str, object]] = []
    for candidate in candidates:
        try:
            # The number before the tags: a file swapped in between then refuses the save, never takes it.
            number = file_number(file_identity(candidate, candidate.stat()))
            values = read_editable_tag_values(candidate, set(_EDITABLE_PHYSICAL_FIELDS))
        except (OSError, RuntimeError, ValueError):
            continue
        tracks.append({"path": str(candidate), **shown_file_mark({"file_number": number}, candidate), **values})

    return {"folder_path": str(folder), "tracks": tracks}
