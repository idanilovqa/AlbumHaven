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

from music_app.services.folders_left_out import FoldersLeftOut


def root_change_targets(root_path: Path, left_out: FoldersLeftOut = FoldersLeftOut()) -> list[Path]:
    """The folders directly under the root in name order, then the root itself; none that is left out."""
    return [*sorted((path for path in root_path.iterdir() if path.is_dir() and not left_out.covers(path)),
                    key=lambda path: path.name.casefold()),
            root_path]


def replay_root_change_journal(config: Mapping[str, object], *, logger, connect=None) -> None:
    """Replay the save's journal by key before the folder passes. A refusal or a concurrent writer's conflict
    leaves the journal to its owner's drain, which runs after the passes; the passes still publish their own
    folders (owner, 2026-12-07: "hand the conflict to the journal drain and let the per-folder passes
    continue")."""
    from music_app.services.gallery_projection_postgres import GalleryPublicationConflict
    from music_app.services.relation_projection_postgres import RelationReconciliationRequired
    from music_app.services.scoped_relation_projection import ensure_pending_relation_projection_ready

    try:
        ensure_pending_relation_projection_ready(config, connect=connect, keyed_only=True)
    except (RelationReconciliationRequired, GalleryPublicationConflict) as refusal:
        logger.warning("Root change journal left for its owner: %s", refusal)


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
    # A folder left out or taken back in (``changed_folder``) is one pass over that folder of a root that
    # stays: it publishes what is read there now and removes its stored files that are not.
    changed_folders = [(str(root.get("id") or ""), Path(str(root.get("path") or "")))
                       for root in added if root.get("changed_folder")]
    readable: list[tuple[str, Path, FoldersLeftOut]] = []
    for root in added:
        if root.get("changed_folder"):
            continue
        root_id, root_path = str(root.get("id") or ""), Path(str(root.get("path") or ""))
        if folder_is_readable(root_path):
            readable.append((root_id, root_path, FoldersLeftOut.of_roots((root,))))
        else:
            reconcile_unreachable_root(root_id)
    passes = [(root_id, folder, False) for root_id, root_path, left_out in readable
              for folder in root_change_targets(root_path, left_out)[:-1]]
    passes += [(root_id, root_path, True) for root_id, root_path, _left_out in readable]
    passes += [(root_id, folder, True) for root_id, folder in changed_folders]
    for root_id, target, whole_root in passes:
        if stop_requested():
            return reconciled
        # Folder passes only publish; the whole-root pass also finds the root's files gone from disk.
        reconcile_target(root_id, target, whole_root=whole_root)
        reconciled += 1
    drain_journal()
    return reconciled
