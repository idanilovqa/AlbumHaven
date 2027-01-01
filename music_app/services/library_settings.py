from __future__ import annotations

from collections.abc import Callable
import logging

from music_app.services.library_roots import (
    COVER_FIXES_KEY,
    METADATA_CORRECTIONS_KEY,
    RARE_LOSSLESS_FORMAT_KEY,
    library_root_cache_identity,
    library_root_settings_identity,
    load_library_root_settings,
    save_library_root_settings,
)


JsonDict = dict[str, object]
StatusPayloadBuilder = Callable[[], JsonDict]
RefreshStarter = Callable[..., bool | None]
RootSettingsSaver = Callable[[dict[str, object], object], JsonDict]
RootSettingsLoader = Callable[[dict[str, object]], JsonDict]
RootIdentityLoader = Callable[[dict[str, object]], str]
RootChangeQueuer = Callable[[str], bool]
WatchRootsReplacer = Callable[[list[dict[str, object]]], object]
# Added roots (as watched, with their category) to reconcile, and removed ones; True when it was queued.
RootChangeReconciler = Callable[[list[dict[str, object]], list[dict[str, object]]], bool]

_WATCHED_ROOT_SETTING_KEYS = (
    "main_library_roots",
    "hoarding_library_roots",
    "new_arrivals_roots",
)


def save_library_settings_and_start_refresh(
    config: dict[str, object],
    raw_payload: object,
    *,
    library_state: dict[str, object],
    library_id=None, media_host_library_id=None,
    start_background_refresh: RefreshStarter,
    build_status_payload: StatusPayloadBuilder,
    save_root_settings: RootSettingsSaver = save_library_root_settings,
    load_root_settings: RootSettingsLoader = load_library_root_settings,
    replace_watch_roots: WatchRootsReplacer | None = None,
    load_root_identity: RootIdentityLoader = library_root_cache_identity,
    queue_root_change_scan: RootChangeQueuer | None = None,
    reconcile_root_changes: RootChangeReconciler | None = None,
) -> JsonDict:
    """A save always saves. When the roots changed, only the changed roots are indexed (owner, 2026-12-01:
    "Yes, only changed folders"): ``reconcile_root_changes`` reconciles each added root through the watcher's
    per-item path, its albums publishing as they are read, and drains the albums a removed root journaled
    (0316 hides them at once). Without that reconciler the old full scan starts, or is queued behind the
    running one. Unchanged roots stay covered by the watcher and the user's Full Rescan.

    A payload without the corrections mode, the rare lossless format or the cover fixes keeps the stored one."""
    scan_was_running = bool(library_state.get("scan_in_progress"))
    scope = {"library_id": library_id, "media_host_library_id": media_host_library_id} if library_id is not None or media_host_library_id is not None else {}
    previous = load_root_settings(config, **scope)
    if isinstance(raw_payload, dict):
        raw_payload = {**{key: previous[key] for key in (METADATA_CORRECTIONS_KEY, RARE_LOSSLESS_FORMAT_KEY, COVER_FIXES_KEY)
                          if key in previous}, **raw_payload}
    normalized = save_root_settings(config, raw_payload, **scope)
    roots_changed = library_root_settings_identity(normalized) != library_root_settings_identity(previous)
    watched_roots = _roots_by_category(normalized)
    watcher_warning = None
    if replace_watch_roots is not None:
        try:
            replace_watch_roots(watched_roots)
        except Exception as exc:
            # Settings already committed. Continue their inventory refresh; the
            # runtime replacement boundary records health for affected roots.
            logging.getLogger(__name__).warning("Unable to attach updated library watchers (%s).", type(exc).__name__)
            watcher_warning = "Automatic library updates are unavailable. Run Full Rescan after library changes."
    if roots_changed and reconcile_root_changes is not None:
        previous_roots = _roots_by_category(previous)
        added = [root for root in watched_roots if _root_key(root) not in {_root_key(r) for r in previous_roots}]
        removed = [root for root in previous_roots if _root_key(root) not in {_root_key(r) for r in watched_roots}]
        return {
            "settings": normalized,
            "status": build_status_payload(),
            "refresh_started": False,
            "refresh_queued": False,
            "roots_reconciling": bool(reconcile_root_changes(added, removed)),
            **({"watcher_warning": watcher_warning} if watcher_warning else {}),
        }
    queued = False
    start = roots_changed and not scan_was_running
    if roots_changed and scan_was_running:
        queued = queue_root_change_scan is not None and queue_root_change_scan(load_root_identity(config))
        start = not queued  # the running scan ended during the save
    started = False
    if start:
        # Only for a scan of its own. Its covers: the lookup for the albums that scan adds (case 65).
        library_state["last_error"] = None
        started = start_background_refresh(force=True, scan_mode="library_settings_update") is not False
        if not started and queue_root_change_scan is not None:
            queued = queue_root_change_scan(load_root_identity(config))  # a scan began during the save
    return {
        "settings": normalized,
        "status": build_status_payload(),
        "refresh_started": started,
        "refresh_queued": queued,
        **({"watcher_warning": watcher_warning} if watcher_warning else {}),
    }


def _roots_by_category(settings: dict[str, object]) -> list[dict[str, object]]:
    return [
        {**root, "category": category}
        for category in _WATCHED_ROOT_SETTING_KEYS
        for root in list(settings.get(category) or [])
        if isinstance(root, dict)
    ]


def _root_key(root: dict[str, object]) -> tuple[str, str, str]:
    """A root is the same root while its id, path and category are; any change indexes it as added."""
    return (str(root.get("id") or ""), str(root.get("path") or "").strip(), str(root.get("category") or ""))
