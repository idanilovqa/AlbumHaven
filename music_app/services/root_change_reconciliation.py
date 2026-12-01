"""Save and index after a root change indexes only the changed roots (owner, 2026-12-01: "Yes, only changed
folders").

An added root is reconciled through the watcher's targeted, per-item publication, one folder directly under
it at a time, so its albums appear as each folder is read; a last pass over the root covers its own files and
anything deleted. A removed root's albums are hidden the moment its row is deactivated (0316), which also
journaled them; the keyed journal drain publishes them. No whole-library work runs: no missing-file scan of
other roots and no full snapshot publication. The user's Full Rescan stays a full rescan.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from pathlib import Path


def root_change_targets(root_path: Path) -> list[Path]:
    """The folders directly under the root in name order, then the root itself."""
    return [*sorted((path for path in root_path.iterdir() if path.is_dir()), key=lambda path: path.name.casefold()),
            root_path]


def reconcile_root_changes(
    added_roots: Iterable[Mapping[str, object]],
    removed_roots: Iterable[Mapping[str, object]],
    *,
    reconcile_target: Callable[[str, Path], object],
    reconcile_unreachable_root: Callable[[str], object],
    folder_is_readable: Callable[[Path], bool],
    stop_requested: Callable[[], bool],
    drain_journal: Callable[[], object],
) -> int:
    """Reconcile each added root folder by folder, then drain the journal. Returns the targets reconciled."""
    reconciled = 0
    added = [dict(root) for root in added_roots]
    for root in added:
        root_id, root_path = str(root.get("id") or ""), Path(str(root.get("path") or ""))
        if not folder_is_readable(root_path):
            reconcile_unreachable_root(root_id)
            continue
        for target in root_change_targets(root_path):
            if stop_requested():
                return reconciled
            reconcile_target(root_id, target)
            reconciled += 1
    if added or list(removed_roots):
        drain_journal()
    return reconciled
