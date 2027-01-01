from __future__ import annotations

from collections.abc import Iterable
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
from threading import RLock

from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore
from config import PERSISTENCE_BACKEND_POSTGRES


_MAIN_ROOTS_KEY = "main_library_roots"
_HOARD_ROOTS_KEY = "hoarding_library_roots"
_NEW_ARRIVALS_ROOTS_KEY = "new_arrivals_roots"
_ROOT_KEYS = (_MAIN_ROOTS_KEY, _HOARD_ROOTS_KEY, _NEW_ARRIVALS_ROOTS_KEY)
_ALLOWED_LAYOUT_MODES = {"genre/artist", "artist", "album-at-root"}
_CATEGORY_SLUGS = {
    _MAIN_ROOTS_KEY: "main_library",
    _HOARD_ROOTS_KEY: "hoard",
    _NEW_ARRIVALS_ROOTS_KEY: "new_arrivals",
}
_CATEGORY_LABELS = {
    _MAIN_ROOTS_KEY: "Main Library",
    _HOARD_ROOTS_KEY: "Hoard",
    _NEW_ARRIVALS_ROOTS_KEY: "New Arrivals",
}
_CATEGORY_BADGE_LABELS = {
    _MAIN_ROOTS_KEY: None,
    _HOARD_ROOTS_KEY: "Hoard",
    _NEW_ARRIVALS_ROOTS_KEY: "New",
}
# Library Data Corrections: "display_only" (default) shows readable text
# without touching media; "write_tags" also writes the corrections into tags.
METADATA_CORRECTIONS_KEY = "metadata_corrections"
METADATA_CORRECTIONS_DISPLAY_ONLY = "display_only"
METADATA_CORRECTIONS_WRITE_TAGS = "write_tags"
_METADATA_CORRECTIONS_MODES = (METADATA_CORRECTIONS_DISPLAY_ONLY, METADATA_CORRECTIONS_WRITE_TAGS)
# "Convert rare lossless formats to": the format the files a split makes of a disc image (".iso.wv") are written in,
# "flac" (default, no quality loss) or "mp3" (320 kbps).
RARE_LOSSLESS_FORMAT_KEY = "rare_lossless_format"
RARE_LOSSLESS_FORMATS = ("flac", "mp3")
# "Fix certain cover problems automatically": "automatic" (default) lets the cover check select an album's own cover
# that is a file of its folder in place of another recording's, without writing a file; "off" only tells.
COVER_FIXES_KEY = "cover_fixes"
COVER_FIXES = ("automatic", "off")
_CONFIGURED_ROOT_PATHS_SNAPSHOT_KEY = "_library_root_paths_snapshot"
# The same roots with their ids, stored and dropped with the paths.
_CONFIGURED_ROOTS_SNAPSHOT_KEY = "_library_roots_snapshot"
# Moves with every roots save, so a read that started before one never publishes over it.
_CONFIGURED_ROOT_PATHS_GENERATION_KEY = "_library_root_paths_snapshot_generation"
# Guards the snapshot and its generation, and serializes saves. Reads of the roots run outside it: several cover
# workers used to queue behind one Postgres read on a snapshot miss and all answer at once.
_CONFIGURED_ROOT_PATHS_SNAPSHOT_LOCK = RLock()


def _root_paths_from_settings(settings: object) -> tuple[Path, ...]:
    """Validated settings hold resolved root paths (a save resolves them)."""
    if not isinstance(settings, dict):
        return ()
    return tuple(
        Path(str(root["path"]))
        for category_key in _ROOT_KEYS
        for root in list(settings.get(category_key) or [])
        if isinstance(root, dict) and str(root.get("path") or "").strip()
    )


def _store_configured_root_paths_snapshot(
    config: dict[str, object],
    settings: object,
) -> tuple[Path, ...]:
    root_paths = _root_paths_from_settings(settings)
    config[_CONFIGURED_ROOT_PATHS_SNAPSHOT_KEY] = root_paths
    config[_CONFIGURED_ROOTS_SNAPSHOT_KEY] = tuple(
        (str(root.get("id") or ""), Path(str(root["path"])))
        for category_key in _ROOT_KEYS
        for root in list(settings.get(category_key) or [])
        if isinstance(root, dict) and str(root.get("path") or "").strip()
    ) if isinstance(settings, dict) else ()
    return root_paths


def _root_paths_generation(config: dict[str, object]) -> int:
    """Read under the snapshot lock; each save moves it on (`_next_root_paths_generation`)."""
    return int(config.get(_CONFIGURED_ROOT_PATHS_GENERATION_KEY) or 0)


def _next_root_paths_generation(config: dict[str, object]) -> None:
    config[_CONFIGURED_ROOT_PATHS_GENERATION_KEY] = _root_paths_generation(config) + 1


def _keep_root_paths_read_at(config: dict[str, object], settings: object, generation: int) -> tuple[Path, ...]:
    """The roots read at `generation`, published unless a save came in during the read: then the save's own snapshot
    (or, after a scoped save, none until the next read) stands, and the reader gets the saved roots if there are any."""
    with _CONFIGURED_ROOT_PATHS_SNAPSHOT_LOCK:
        if _root_paths_generation(config) == generation:
            return _store_configured_root_paths_snapshot(config, settings)
        current = config.get(_CONFIGURED_ROOT_PATHS_SNAPSHOT_KEY)
    return current if isinstance(current, tuple) else _root_paths_from_settings(settings)


def load_library_root_settings(
    config: dict[str, object],
    *,
    connection: object | None = None,
    library_id=None, media_host_library_id=None,
) -> dict[str, object]:
    if library_id is not None or media_host_library_id is not None:
        from music_app.services.scoped_library_roots import load_scoped_roots
        return load_scoped_roots(PostgresLibraryRootSettingsStore(config), library_id=library_id, media_host_library_id=media_host_library_id)
    from music_app.services.persistence_selection import select_runtime_persistence_adapter

    with _CONFIGURED_ROOT_PATHS_SNAPSHOT_LOCK:
        generation = _root_paths_generation(config)
    selection = select_runtime_persistence_adapter("library_roots", config)
    if selection.effective_backend != PERSISTENCE_BACKEND_POSTGRES:
        raise ValueError("Postgres runtime persistence adapter is unavailable for library_roots.")
    store = PostgresLibraryRootSettingsStore(config)
    settings = (
        store.load_settings(connection=connection)
        if connection is not None
        else store.load_settings()
    )
    _keep_root_paths_read_at(config, settings, generation)
    return settings


def save_library_root_settings(config: dict[str, object], raw_payload: object, *, library_id=None, media_host_library_id=None) -> dict[str, object]:
    if library_id is not None or media_host_library_id is not None:
        from music_app.services.scoped_library_roots import save_scoped_roots
        with _CONFIGURED_ROOT_PATHS_SNAPSHOT_LOCK:
            result = save_scoped_roots(PostgresLibraryRootSettingsStore(config), raw_payload, library_id=library_id, media_host_library_id=media_host_library_id)
            # The process-wide snapshot holds the bootstrap library's roots, never a
            # scoped library's; drop it so the next reader reloads the global roots.
            config.pop(_CONFIGURED_ROOT_PATHS_SNAPSHOT_KEY, None)
            config.pop(_CONFIGURED_ROOTS_SNAPSHOT_KEY, None)
            _next_root_paths_generation(config)
            return result
    from music_app.services.persistence_selection import select_runtime_persistence_adapter

    with _CONFIGURED_ROOT_PATHS_SNAPSHOT_LOCK:
        selection = select_runtime_persistence_adapter("library_roots", config)
        if selection.effective_backend != PERSISTENCE_BACKEND_POSTGRES:
            raise ValueError("Postgres runtime persistence adapter is unavailable for library_roots.")
        settings = PostgresLibraryRootSettingsStore(config).save_settings(raw_payload)
        _store_configured_root_paths_snapshot(config, settings)
        _next_root_paths_generation(config)
        return settings


def configured_library_root_paths_snapshot(
    config: dict[str, object],
    *,
    connection: object | None = None,
) -> tuple[Path, ...]:
    with _CONFIGURED_ROOT_PATHS_SNAPSHOT_LOCK:
        cached_root_paths = config.get(_CONFIGURED_ROOT_PATHS_SNAPSHOT_KEY)
        generation = _root_paths_generation(config)
    if isinstance(cached_root_paths, tuple):
        return cached_root_paths
    settings = (
        load_library_root_settings(config, connection=connection)
        if connection is not None
        else load_library_root_settings(config)
    )
    return _keep_root_paths_read_at(config, settings, generation)


def configured_library_roots_snapshot(config: dict[str, object]) -> tuple[tuple[str, Path], ...]:
    """Each configured root's (id, path), from the snapshot ``configured_library_root_paths_snapshot`` holds and
    loads: no read while that snapshot is held."""
    configured_library_root_paths_snapshot(config)
    with _CONFIGURED_ROOT_PATHS_SNAPSHOT_LOCK:
        held = config.get(_CONFIGURED_ROOTS_SNAPSHOT_KEY)
    return held if isinstance(held, tuple) else ()


def normalize_library_root_settings(raw_payload: object, *, fallback_main_root: Path) -> dict[str, object]:
    payload = raw_payload if isinstance(raw_payload, dict) else {}

    return _validated_root_identities(_normalize_library_root_settings_payload(
        _with_resolved_paths(payload),
        fallback_main_root=fallback_main_root,
    ))


def normalize_persisted_library_root_settings(raw_payload: object) -> dict[str, object]:
    """Validates settings about to be saved, resolving their paths once."""
    if not isinstance(raw_payload, dict):
        raise ValueError("Persisted library root settings must be a JSON object.")
    return _validated_root_identities(read_persisted_library_root_settings(_with_resolved_paths(raw_payload)))


def _all_roots(settings: dict[str, object]) -> list[dict[str, object]]:
    return [
        root
        for category in _ROOT_KEYS
        for root in (settings.get(category) or [])
        if isinstance(root, dict)
    ]


def _validated_root_identities(settings: dict[str, object]) -> dict[str, object]:
    """Reject a root that is another root's folder, or nests in it, under another path: a mapped drive and its
    UNC share, a link (design 2026-12-08, section 6). Stats each root folder and its parents once per save."""
    overlaps = overlapping_library_roots(_all_roots(settings))
    if overlaps:
        later, earlier = overlaps[0]
        raise ValueError(
            f"Library roots cannot be the same folder or nest under another path: {earlier['path']} and "
            f"{later['path']}"
        )
    return settings


def _directory_identity(path: Path) -> tuple[int, int] | None:
    try:
        stat_result = os.stat(path)
    except (OSError, ValueError):
        return None
    return (int(stat_result.st_dev), int(stat_result.st_ino)) if stat_result.st_ino else None


def overlapping_library_roots(
    roots: list[dict[str, object]],
) -> list[tuple[dict[str, object], dict[str, object]]]:
    """Pairs (later root, earlier root) whose folders are one folder, or one inside the other, by directory
    identity rather than by path. A handful of stats: each root folder and its parents."""
    lineages: list[tuple[dict[str, object], tuple[int, int] | None, set[tuple[int, int]]]] = []
    for root in roots:
        path = Path(str(root.get("path") or ""))
        if not str(path):
            continue
        own = _directory_identity(path)
        lineage = {identity for folder in path.parents if (identity := _directory_identity(folder)) is not None}
        if own is not None:
            lineage.add(own)
        lineages.append((root, own, lineage))
    overlaps = []
    for index, (later, later_own, later_lineage) in enumerate(lineages):
        for earlier, earlier_own, earlier_lineage in lineages[:index]:
            if (later_own is not None and later_own in earlier_lineage) or (
                earlier_own is not None and earlier_own in later_lineage
            ):
                overlaps.append((later, earlier))
                break
    return overlaps


def read_persisted_library_root_settings(raw_payload: object) -> dict[str, object]:
    """Validates stored settings. Their save resolved every path, so reading
    them never asks the filesystem (a root may be on a slow network drive)."""
    if not isinstance(raw_payload, dict):
        raise ValueError("Persisted library root settings must be a JSON object.")
    normalized = _normalize_library_root_settings_payload(raw_payload, fallback_main_root=None)
    if not normalized[_MAIN_ROOTS_KEY]:
        raise ValueError("At least one Main Library root is required.")
    return normalized


def _resolved_path(value: str) -> Path:
    return Path(value).expanduser().resolve(strict=False)


def _with_resolved_paths(payload: dict[str, object]) -> dict[str, object]:
    """The payload with each root path, and each move-policy reference that
    names a path rather than a root id, resolved."""
    resolved = dict(payload)
    root_ids: set[str] = set()
    for category in _ROOT_KEYS:
        entries = payload.get(category)
        if not isinstance(entries, list):
            continue
        resolved_entries: list[object] = []
        for index, raw_entry in enumerate(entries, start=1):
            entry = {"path": raw_entry} if isinstance(raw_entry, str) else raw_entry
            if isinstance(entry, dict):
                root_ids.add(_root_entry_id(entry, category=category, index=index))
                path_value = str(entry.get("path") or "").strip()
                if path_value:
                    entry = {**entry, "path": str(_resolved_path(path_value))}
            resolved_entries.append(entry)
        resolved[category] = resolved_entries
    policy = payload.get("move_policy")
    if isinstance(policy, dict):
        resolved["move_policy"] = {
            field: (
                str(_resolved_path(value.strip()))
                if isinstance(value, str) and value.strip() and value.strip() not in root_ids
                else value
            )
            for field, value in policy.items()
        }
    return resolved


def refuse_new_roots_outside(bases: list[str], current: dict[str, object], submitted: dict[str, object]) -> None:
    """A folder added as a library root must be inside a folder the operator opened for the library. Roots already
    saved stay valid. A path is compared as written before anything looks it up: on Windows a lookup of a network
    path already signs in to the server it names."""
    allowed = {_path_key(path) for base in bases for path in (Path(os.path.abspath(base)), _resolved_path(base))}
    known = {_path_key(path) for path in _root_paths_from_settings(current)}

    def inside(path: Path) -> bool:
        return _path_key(path) in known or any(_path_key(folder) in allowed for folder in (path, *path.parents))

    policy = submitted.get("move_policy")
    # A move policy names a root by its id or by its path.
    named = [value for value in (policy.values() if isinstance(policy, dict) else ()) if re.search(r"[\\/:~]", str(value))]
    for category in _ROOT_KEYS:
        entries = submitted.get(category)
        named += [entry.get("path") if isinstance(entry, dict) else entry for entry in entries] if isinstance(entries, list) else []
    for value in named:
        text = str(value or "").strip()
        if text and not (inside(Path(os.path.abspath(os.path.expanduser(text)))) and inside(_resolved_path(text))):
            raise ValueError(f"This folder is outside the folders opened for the library on the server: {text}")


def _root_entry_id(entry: dict[str, object], *, category: str, index: int) -> str:
    return str(entry.get("id") or f"{category}-{index}").strip()


def empty_library_root_settings() -> dict[str, object]:
    return {
        "version": 1,
        _MAIN_ROOTS_KEY: [],
        _HOARD_ROOTS_KEY: [],
        _NEW_ARRIVALS_ROOTS_KEY: [],
        "move_policy": {},
        METADATA_CORRECTIONS_KEY: METADATA_CORRECTIONS_DISPLAY_ONLY,
        RARE_LOSSLESS_FORMAT_KEY: RARE_LOSSLESS_FORMATS[0],
        COVER_FIXES_KEY: COVER_FIXES[0],
    }


def _normalize_library_root_settings_payload(
    payload: dict[str, object],
    *,
    fallback_main_root: Path | None,
) -> dict[str, object]:

    main_roots = _normalize_root_entries(payload.get(_MAIN_ROOTS_KEY), category=_MAIN_ROOTS_KEY)
    if not main_roots and fallback_main_root is not None:
        main_roots = [{
            "id": "main-library-root-1",
            "path": str(fallback_main_root),
            "layout_mode": "artist",
        }]
    hoard_roots = _normalize_root_entries(payload.get(_HOARD_ROOTS_KEY), category=_HOARD_ROOTS_KEY)
    new_arrivals_roots = _normalize_root_entries(payload.get(_NEW_ARRIVALS_ROOTS_KEY), category=_NEW_ARRIVALS_ROOTS_KEY)

    _validate_root_overlap(
        [*main_roots, *hoard_roots, *new_arrivals_roots],
    )

    move_policy = _normalize_move_policy(
        payload.get("move_policy"),
        main_roots=main_roots,
        hoard_roots=hoard_roots,
    )

    return {
        "version": 1,
        _MAIN_ROOTS_KEY: main_roots,
        _HOARD_ROOTS_KEY: hoard_roots,
        _NEW_ARRIVALS_ROOTS_KEY: new_arrivals_roots,
        "move_policy": move_policy,
        METADATA_CORRECTIONS_KEY: _normalize_metadata_corrections(payload.get(METADATA_CORRECTIONS_KEY)),
        RARE_LOSSLESS_FORMAT_KEY: _normalize_rare_lossless_format(payload.get(RARE_LOSSLESS_FORMAT_KEY)),
        COVER_FIXES_KEY: _normalize_cover_fixes(payload.get(COVER_FIXES_KEY)),
    }


def _normalize_metadata_corrections(value: object) -> str:
    mode = str(value or METADATA_CORRECTIONS_DISPLAY_ONLY).strip()
    if mode not in _METADATA_CORRECTIONS_MODES:
        raise ValueError(f"Library Data Corrections must be one of: {', '.join(_METADATA_CORRECTIONS_MODES)}.")
    return mode


def _normalize_rare_lossless_format(value: object) -> str:
    chosen = str(value or RARE_LOSSLESS_FORMATS[0]).strip()
    if chosen not in RARE_LOSSLESS_FORMATS:
        raise ValueError(f"Convert rare lossless formats to must be one of: {', '.join(RARE_LOSSLESS_FORMATS)}.")
    return chosen


def _normalize_cover_fixes(value: object) -> str:
    chosen = str(value or COVER_FIXES[0]).strip()
    if chosen not in COVER_FIXES:
        raise ValueError(f"Fix certain cover problems automatically must be one of: {', '.join(COVER_FIXES)}.")
    return chosen


def get_primary_music_root(config: dict[str, object]) -> Path:
    settings = load_library_root_settings(config)
    main_roots = settings.get(_MAIN_ROOTS_KEY)
    if not isinstance(main_roots, list) or not main_roots:
        raise ValueError("Library root settings are not initialized.")
    root = main_roots[0]
    return Path(str(root["path"]))


def get_library_roots(config: dict[str, object]) -> list[dict[str, object]]:
    return _roots_with_category(load_library_root_settings(config))


def _roots_with_category(settings: dict[str, object]) -> list[dict[str, object]]:
    roots: list[dict[str, object]] = []
    for key in _ROOT_KEYS:
        for root in settings.get(key, []):
            if isinstance(root, dict):
                enriched = dict(root)
                enriched["category"] = key
                roots.append(enriched)
    return roots


def library_category_slug(category: object) -> str:
    text = str(category or "").strip()
    if text in _CATEGORY_SLUGS.values():
        return text
    return _CATEGORY_SLUGS.get(text, _CATEGORY_SLUGS[_MAIN_ROOTS_KEY])


def library_category_label(category: object) -> str:
    text = str(category or "").strip()
    if text in _CATEGORY_SLUGS.values():
        for key, slug in _CATEGORY_SLUGS.items():
            if slug == text:
                return _CATEGORY_LABELS[key]
    return _CATEGORY_LABELS.get(text, _CATEGORY_LABELS[_MAIN_ROOTS_KEY])


def library_category_badge_label(category: object) -> str | None:
    text = str(category or "").strip()
    if text in _CATEGORY_SLUGS.values():
        for key, slug in _CATEGORY_SLUGS.items():
            if slug == text:
                return _CATEGORY_BADGE_LABELS[key]
    return _CATEGORY_BADGE_LABELS.get(text, None)


def library_category_slugs() -> list[str]:
    return [
        _CATEGORY_SLUGS[_MAIN_ROOTS_KEY],
        _CATEGORY_SLUGS[_HOARD_ROOTS_KEY],
        _CATEGORY_SLUGS[_NEW_ARRIVALS_ROOTS_KEY],
    ]


def build_root_provenance_payload(root_id: object, category: object) -> dict[str, object]:
    normalized_category = library_category_slug(category)
    return {
        "root_id": str(root_id or "").strip(),
        "category": normalized_category,
        "category_label": library_category_label(normalized_category),
        "badge_label": library_category_badge_label(normalized_category),
    }


def summarize_root_provenance_payloads(payloads: list[dict[str, object]] | tuple[dict[str, object], ...]) -> dict[str, object]:
    normalized_payloads = [payload for payload in payloads if isinstance(payload, dict)]
    root_ids: list[str] = []
    categories: list[str] = []
    category_labels: list[str] = []
    badges: list[str] = []
    seen_ids: set[str] = set()
    seen_categories: set[str] = set()
    seen_badges: set[str] = set()

    for payload in normalized_payloads:
        root_id = str(payload.get("root_id") or "").strip()
        category = library_category_slug(payload.get("category"))
        category_label = library_category_label(category)
        badge_label = library_category_badge_label(category)
        if root_id and root_id not in seen_ids:
            seen_ids.add(root_id)
            root_ids.append(root_id)
        if category not in seen_categories:
            seen_categories.add(category)
            categories.append(category)
            category_labels.append(category_label)
        if badge_label and badge_label not in seen_badges:
            seen_badges.add(badge_label)
            badges.append(badge_label)

    primary_category = categories[0] if len(categories) == 1 else None
    return {
        "root_ids": root_ids,
        "categories": categories,
        "category_labels": category_labels,
        "primary_category": primary_category,
        "primary_category_label": library_category_label(primary_category) if primary_category else None,
        "badges": badges,
        "is_mixed": len(categories) > 1,
    }


def library_root_cache_identity(config: dict[str, object]) -> str:
    """Hash of the settings a scan's stored entries depend on.

    A stored snapshot is reused only while this matches, so settings that do not
    change what a scan reads stay out: changing them must not force every file
    to be re-read. Excluding a key keeps the hash snapshots already carry.
    """
    return library_root_settings_identity(load_library_root_settings(config))


def library_root_settings_identity(settings: dict[str, object]) -> str:
    payload = dict(settings)
    payload.pop(METADATA_CORRECTIONS_KEY, None)
    payload.pop(RARE_LOSSLESS_FORMAT_KEY, None)
    payload.pop(COVER_FIXES_KEY, None)
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def library_root_cache_identities(config: dict[str, object]) -> frozenset[str]:
    """Every identity a snapshot of these same roots may carry.

    Builds before Library Data Corrections left the hash also included the
    corrections setting; a slot still on such a build publishes that form, and
    a browse slot that accepted only the new form found no snapshot at all.
    """
    return _identities_of_settings(load_library_root_settings(config))


def _identities_of_settings(settings: dict[str, object]) -> frozenset[str]:
    legacy = json.dumps(dict(settings), sort_keys=True, separators=(",", ":"))
    return frozenset({library_root_settings_identity(settings), hashlib.sha256(legacy.encode("utf-8")).hexdigest()})


class PinnedRootIdentity(str):
    """A scan's root identity, with every stored form that means the same roots.

    It stays comparable after the settings change under the running scan."""

    same_roots: frozenset[str]


def pin_library_scan_roots(config: dict[str, object]) -> tuple[list[dict[str, object]], PinnedRootIdentity]:
    """The roots one scan walks and the identity it loads and publishes under, from one settings read."""
    settings = load_library_root_settings(config)
    identity = PinnedRootIdentity(library_root_settings_identity(settings))
    identity.same_roots = _identities_of_settings(settings)
    return _roots_with_category(settings), identity


def resolve_configured_media_path(
    config: dict[str, object],
    raw_path: str,
    *,
    require_file: bool = True,
    require_exists: bool = True,
    configured_root_paths: list[Path] | tuple[Path, ...] | None = None,
) -> Path | None:
    """Resolves one path, loading the root settings unless given a snapshot.

    A caller resolving many paths loads the roots once and calls
    `resolve_media_path_within_roots` per path.
    """
    if not raw_path:
        return None
    return resolve_media_path_within_roots(
        raw_path,
        configured_root_paths if configured_root_paths is not None else iter_library_root_paths(config),
        require_file=require_file,
        require_exists=require_exists,
    )


def resolve_media_path_within_roots(
    raw_path: str,
    root_paths: Iterable[Path],
    *,
    require_file: bool = True,
    require_exists: bool = True,
) -> Path | None:
    """Resolves a path under a snapshot of the configured roots."""
    if not raw_path:
        return None

    candidate = Path(str(raw_path)).expanduser()
    matched_paths: list[Path] = []
    root_paths = list(root_paths)
    if candidate.is_absolute():
        try:
            resolved_candidate = candidate.resolve(strict=False)
        except (OSError, RuntimeError):
            return None
        for root in root_paths:
            try:
                resolved_candidate.relative_to(root)
            except ValueError:
                continue
            return (
                resolved_candidate
                if _path_matches_requirements(
                    resolved_candidate,
                    require_file=require_file,
                    require_exists=require_exists,
                )
                else None
            )
        return None

    for root in root_paths:
        resolved = _resolve_candidate_under_root(
            root=root,
            candidate=candidate,
            require_file=require_file,
            require_exists=require_exists,
        )
        if resolved is not None:
            matched_paths.append(resolved)

    if not matched_paths:
        return None

    unique_matches = []
    seen: set[str] = set()
    for match in matched_paths:
        key = _path_key(match)
        if key in seen:
            continue
        seen.add(key)
        unique_matches.append(match)
    if len(unique_matches) != 1:
        return None
    return unique_matches[0]


def relative_parts_within_roots(
    raw_path: str,
    configured_root_paths: tuple[Path, ...],
) -> tuple[str, ...] | None:
    """A path's parts below the first configured root holding it.

    Lexical only: shaping inventory paths for display or matching never touches
    the filesystem or reloads root settings. For many paths against one root
    snapshot, call one RootRelativeParts instead.
    """
    return RootRelativeParts(configured_root_paths)(raw_path)


class RootRelativeParts:
    """relative_parts_within_roots for many paths against one root snapshot.

    Each root is parsed once per path flavour, and an anchored path is matched
    by comparing the strings of itself and its parents with each root's, as
    pathlib's ``relative_to`` compares them (case-folded for Windows paths),
    instead of building a path object per parent and root.
    """

    def __init__(self, configured_root_paths: Iterable[Path]) -> None:
        self._roots = tuple(configured_root_paths)
        self._parsed: dict[type, list[tuple[PurePosixPath | PureWindowsPath, str, int]]] = {}

    def _parsed_roots(self, path_type: type) -> list[tuple[PurePosixPath | PureWindowsPath, str, int]]:
        parsed = self._parsed.get(path_type)
        if parsed is None:
            parsed = []
            for configured_root in self._roots:
                root = path_type(str(configured_root))
                # (root, its case-normalized string, the number of its parts below the anchor)
                parsed.append((root, _normcase(path_type, str(root)), len(root.parts) - bool(root.anchor)))
            self._parsed[path_type] = parsed
        return parsed

    def __call__(self, raw_path: object) -> tuple[str, ...] | None:
        raw_path = str(raw_path or "").strip()
        if not raw_path:
            return None
        path_type = (
            PureWindowsPath
            if re.match(r"^[A-Za-z]:[\\/]", raw_path) or "\\" in raw_path
            else PurePosixPath
        )
        candidate = path_type(raw_path)
        anchor = candidate.anchor
        tail = candidate.parts[1:] if anchor else candidate.parts
        prefixes: set[str] | None = None
        for root, root_key, root_depth in self._parsed_roots(path_type):
            if not anchor or (root.drive and not root.root):
                # An unanchored path, or a root without a separator (a bare drive such as "C:"), keeps pathlib's own
                # comparison; inventory paths and configured roots are anchored.
                try:
                    parts = candidate.relative_to(root).parts
                except ValueError:
                    continue
            else:
                if prefixes is None:
                    # The candidate itself and each of its parents, as pathlib formats and compares them.
                    sep = "\\" if path_type is PureWindowsPath else "/"
                    prefixes = {
                        _normcase(path_type, anchor + sep.join(tail[:depth])) for depth in range(len(tail) + 1)
                    }
                if root_key not in prefixes:
                    continue
                parts = tail[root_depth:]
                if path_type is PureWindowsPath and any(part[1:2] == ":" for part in parts):
                    # A part that reads as a drive (``X:``): relative_to's own result, which differs by Python version.
                    parts = candidate.relative_to(root).parts
            if parts and all(part not in {"", ".", ".."} for part in parts):
                return tuple(parts)
        return None


def library_folder_line(folder: object, roots: Iterable[dict[str, object]]) -> str:
    """A folder as a dialog names it without its disk path: its library root's name and the path below that root
    ("Main Library\\Artist\\Album"), the root being the longest of ``roots`` ({path, category}) that holds it.
    Outside every root, or at a root itself, the folder's own name. Lexical: nothing is read."""
    text = str(folder or "").strip()
    if not text:
        return ""
    windows = bool(re.match(r"^[A-Za-z]:[\\/]", text)) or "\\" in text
    best: tuple[str, ...] | None = None
    category: object = None
    for root in roots:
        root_path = str(root.get("path") or "").strip() if isinstance(root, dict) else ""
        # The root as configured, parsed in the folder's own flavour (a Path would turn "/srv" into "\\srv").
        parts = RootRelativeParts((root_path,))(text) if root_path else None
        if parts and (best is None or len(parts) < len(best)):
            best, category = parts, root.get("category")
    if best is None:
        return (PureWindowsPath if windows else PurePosixPath)(text).name
    return ("\\" if windows else "/").join((library_category_label(category), *best))


def _normcase(path_type: type, text: str) -> str:
    return text.lower() if path_type is PureWindowsPath else text


def open_directory_ref(track_path: object, directory: object) -> str:
    """Names `directory` by a track file inside it and how many folders up from that file it is:
    `"<track path>::<levels>"`. The boundary sends the track part as its opaque reference."""
    track = str(track_path or "").strip()
    folder = str(directory or "").strip()
    if not track or not folder:
        return ""
    kind = PureWindowsPath if re.match(r"^[A-Za-z]:", track) or "\\" in track else PurePosixPath
    target = kind(folder)
    for levels, parent in enumerate(kind(track).parents):
        if parent == target:
            return f"{track}::{levels}"
    return ""


def _open_directory_from_ref(value: object) -> str:
    track, separator, levels = str(value or "").rpartition("::")
    if not separator or not track or not levels.isdigit():
        return ""
    kind = PureWindowsPath if re.match(r"^[A-Za-z]:", track) or "\\" in track else PurePosixPath
    parents = kind(track).parents
    return str(parents[int(levels)]) if int(levels) < len(parents) else ""


def resolve_album_open_directories(config: dict[str, object], album_payload: dict[str, object]) -> list[Path]:
    root_paths = iter_library_root_paths(config)
    preview_directories = None
    if isinstance(album_payload, dict):
        references = album_payload.get("open_directory_ref")
        preview_directories = (
            [_open_directory_from_ref(value) for value in references]
            if isinstance(references, list) and references
            else album_payload.get("open_directory_paths")
        )
    if isinstance(preview_directories, list):
        resolved_preview_dirs: list[Path] = []
        seen_preview_dirs: set[str] = set()
        for raw_directory in preview_directories:
            resolved_directory = resolve_media_path_within_roots(
                str(raw_directory or ""),
                root_paths,
                require_file=False,
            )
            if resolved_directory is None:
                continue
            key = _path_key(resolved_directory)
            if key in seen_preview_dirs:
                continue
            seen_preview_dirs.add(key)
            resolved_preview_dirs.append(resolved_directory)
        if resolved_preview_dirs:
            return resolved_preview_dirs

    tracks = album_payload.get("tracks") if isinstance(album_payload, dict) else None
    if not isinstance(tracks, list):
        return []

    resolved_dirs: list[Path] = []
    seen: set[str] = set()
    album_name = str(album_payload.get("name") or "").strip()

    for track in tracks:
        if not isinstance(track, dict):
            continue
        resolved_track = resolve_media_path_within_roots(str(track.get("path") or ""), root_paths)
        if resolved_track is None:
            continue

        parent = resolved_track.parent
        open_dir = parent
        if (
            album_name
            and parent.parent
            and parent.parent != parent
            and _is_disc_subfolder(parent)
            and _album_folder_matches(parent.parent, album_name)
        ):
            open_dir = parent.parent
        elif album_name and _album_folder_matches(parent, album_name):
            open_dir = parent

        key = _path_key(open_dir)
        if key in seen:
            continue
        seen.add(key)
        resolved_dirs.append(open_dir)

    return resolved_dirs


def iter_library_root_paths(config: dict[str, object]) -> list[Path]:
    return [Path(str(root["path"])) for root in get_library_roots(config)]


def root_definition_for_path(roots: list[dict[str, object]], path: Path | str) -> dict[str, object] | None:
    candidate = Path(str(path)).resolve(strict=False)
    for root in roots:
        if not isinstance(root, dict):
            continue
        root_path = Path(str(root.get("path") or ""))
        try:
            candidate.relative_to(root_path)
        except Exception:
            continue
        return root
    return None


def _normalize_root_entries(raw_entries: object, *, category: str) -> list[dict[str, object]]:
    entries = raw_entries if isinstance(raw_entries, list) else []
    normalized: list[dict[str, object]] = []
    seen_ids: set[str] = set()

    for index, raw_entry in enumerate(entries, start=1):
        if isinstance(raw_entry, str):
            raw_entry = {"path": raw_entry}
        if not isinstance(raw_entry, dict):
            raise ValueError(f"Invalid {category} entry at position {index}.")
        path_value = str(raw_entry.get("path") or "").strip()
        if not path_value:
            raise ValueError(f"{category} entry {index} is missing a path.")
        root_path = Path(path_value).expanduser()
        root_id = _root_entry_id(raw_entry, category=category, index=index)
        if not root_id:
            raise ValueError(f"{category} entry {index} is missing an id.")
        if root_id in seen_ids:
            raise ValueError(f"Duplicate library root id: {root_id}")
        seen_ids.add(root_id)

        normalized_entry: dict[str, object] = {
            "id": root_id,
            "path": str(root_path),
        }
        if category == _MAIN_ROOTS_KEY:
            layout_mode = str(raw_entry.get("layout_mode") or "artist").strip()
            if layout_mode not in _ALLOWED_LAYOUT_MODES:
                raise ValueError(f"Unsupported Main Library layout mode: {layout_mode}")
            normalized_entry["layout_mode"] = layout_mode
        normalized.append(normalized_entry)

    return normalized


def _normalize_move_policy(
    raw_policy: object,
    *,
    main_roots: list[dict[str, object]],
    hoard_roots: list[dict[str, object]],
) -> dict[str, object]:
    policy = raw_policy if isinstance(raw_policy, dict) else {}
    normalized: dict[str, object] = {}
    preferred_main = str(policy.get("preferred_main_write_root") or "").strip()
    if preferred_main:
        normalized["preferred_main_write_root"] = _normalize_root_reference(
            preferred_main,
            allowed_roots=main_roots,
            field_name="preferred_main_write_root",
        )
    move_new_arrivals_to = str(policy.get("move_new_arrivals_to") or "").strip()
    if move_new_arrivals_to:
        normalized["move_new_arrivals_to"] = _normalize_root_reference(
            move_new_arrivals_to,
            allowed_roots=hoard_roots,
            field_name="move_new_arrivals_to",
        )
    return normalized


def _normalize_root_reference(reference: str, *, allowed_roots: list[dict[str, object]], field_name: str) -> str:
    normalized_reference = reference.strip()
    if not normalized_reference:
        raise ValueError(f"{field_name} cannot be empty.")
    allowed_ids = {str(root.get("id") or "").strip() for root in allowed_roots}
    allowed_paths = {
        _path_key(Path(str(root.get("path") or ""))): str(root.get("id") or "").strip()
        for root in allowed_roots
    }
    if normalized_reference in allowed_ids:
        return normalized_reference

    normalized_path_key = _path_key(Path(normalized_reference).expanduser())
    if normalized_path_key in allowed_paths:
        return allowed_paths[normalized_path_key]

    raise ValueError(f"{field_name} must point at a configured root in the matching category.")


def _validate_root_overlap(roots: list[dict[str, object]]) -> None:
    resolved_roots = [
        (str(root.get("id") or ""), Path(str(root.get("path") or "")))
        for root in roots
    ]
    if not resolved_roots:
        raise ValueError("At least one Main Library root is required.")

    seen_paths: dict[str, str] = {}
    for root_id, root_path in resolved_roots:
        path_key = _path_key(root_path)
        if path_key in seen_paths:
            raise ValueError(f"Duplicate library root path: {root_path}")
        seen_paths[path_key] = root_id

    for index, (_, left_path) in enumerate(resolved_roots):
        for _, right_path in resolved_roots[index + 1:]:
            if _paths_overlap(left_path, right_path):
                raise ValueError(
                    f"Library roots cannot overlap or nest: {left_path} and {right_path}"
                )


def _resolve_candidate_under_root(
    *,
    root: Path,
    candidate: Path,
    require_file: bool,
    require_exists: bool,
) -> Path | None:
    candidate_under_root = candidate if candidate.is_absolute() else root / candidate
    try:
        resolved = candidate_under_root.resolve(strict=False)
        resolved.relative_to(root)
    except Exception:
        return None
    return (
        resolved
        if _path_matches_requirements(
            resolved,
            require_file=require_file,
            require_exists=require_exists,
        )
        else None
    )


def _path_matches_requirements(
    resolved: Path,
    *,
    require_file: bool,
    require_exists: bool,
) -> bool:
    try:
        if (require_exists or require_file) and not resolved.exists():
            return False
        if require_file:
            return resolved.is_file()
        if require_exists:
            return resolved.is_dir()
    except OSError:
        return False
    return True


def _paths_overlap(left: Path, right: Path) -> bool:
    try:
        left.relative_to(right)
        return True
    except Exception:
        pass
    try:
        right.relative_to(left)
        return True
    except Exception:
        return False


def _path_key(path: Path) -> str:
    """Compares paths already resolved (settings roots, resolved media paths)."""
    return os.path.normcase(str(path))


_DISC_FOLDER_NAMES = ("cd", "disc", "disk")


def _is_disc_subfolder(path: Path) -> bool:
    name = " ".join(path.name.strip().replace("_", " ").replace("-", " ").split()).casefold()
    return any(name.startswith(prefix) and any(char.isdigit() for char in name) for prefix in _DISC_FOLDER_NAMES)


def _album_folder_matches(parent: Path, album_name: str) -> bool:
    return _normalize_album_folder_name(parent.name) == _normalize_album_folder_name(album_name)


def _normalize_album_folder_name(value: str) -> str:
    text = " ".join((value or "").strip().split())
    if not text:
        return ""
    text = re.sub(r"^\d{4}\s*[-_.: ]+\s*", "", text)
    text = re.sub(r"\s*[-_.: ]+\d{4}$", "", text)
    text = re.sub(r"^[\[(]\d{4}[\])]\s*", "", text)
    text = re.sub(r"\s*[\[(]\d{4}[\])]\s*$", "", text)
    text = re.sub(r"[_\-]+", " ", text)
    return " ".join(text.split()).casefold()
