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
    reconcile_target: Callable[..., object],
    reconcile_unreachable_root: Callable[[str], object],
    folder_is_readable: Callable[[Path], bool],
    stop_requested: Callable[[], bool],
    replay_journal: Callable[[], object],
    drain_journal: Callable[[], object],
) -> int:
    """Replay the save's journal, reconcile every added root's folders, then each root's own pass, then drain.

    Every root's first albums publish before any root's whole-root pass (owner, 2026-12-01: the first added
    album is shown at once, the rest as they are read). The save journaled its roots (0316: a root with no
    files journals album zero); replayed by key before the first pass, each pass publishes its own albums
    instead of deferring to a background drain that races the passes after it. Returns the targets reconciled."""
    reconciled = 0
    added = [dict(root) for root in added_roots]
    removed = list(removed_roots)
    if not added and not removed:
        return reconciled
    replay_journal()
    readable: list[tuple[str, Path]] = []
    for root in added:
        root_id, root_path = str(root.get("id") or ""), Path(str(root.get("path") or ""))
        if folder_is_readable(root_path):
            readable.append((root_id, root_path))
        else:
            reconcile_unreachable_root(root_id)
    passes = [(root_id, folder, False) for root_id, root_path in readable
              for folder in root_change_targets(root_path)[:-1]]
    passes += [(root_id, root_path, True) for root_id, root_path in readable]
    for root_id, target, whole_root in passes:
        if stop_requested():
            return reconciled
        # Folder passes only publish; the whole-root pass also finds the root's files gone from disk.
        reconcile_target(root_id, target, whole_root=whole_root)
        reconciled += 1
    drain_journal()
    return reconciled
