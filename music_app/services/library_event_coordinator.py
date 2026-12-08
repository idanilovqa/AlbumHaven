"""Deterministic debounce and stable-write coordination for library events."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event, Lock, Timer
from time import monotonic

from music_app.services.library_reconciliation import LibraryEvent, LibraryEventKind


@dataclass(frozen=True, slots=True)
class TargetedMove:
    source: Path
    destination: Path
    source_root_id: str
    destination_root_id: str
    is_directory: bool = False


@dataclass(frozen=True, slots=True)
class TargetedReconciliationRequest:
    root_id: str
    paths: frozenset[Path] = frozenset()
    deleted_paths: frozenset[Path] = frozenset()
    deleted_subtrees: frozenset[Path] = frozenset()
    moves: tuple[TargetedMove, ...] = ()
    preserved_subtrees: frozenset[Path] = frozenset()
    # Each file path the events created (+1), deleted (-1) or moved (-1 at the source, +1 at the
    # destination), net: how the stored folder file counts change without listing any folder.
    file_count_changes: tuple[tuple[Path, int], ...] = ()


def merge_file_count_changes(*changes: tuple[tuple[Path, int], ...]) -> tuple[tuple[Path, int], ...]:
    """The net of several requests' file count changes, in path order, zeros dropped."""
    net: dict[Path, int] = {}
    for items in changes:
        for path, change in items:
            net[path] = net.get(path, 0) + change
    return tuple(sorted(((path, change) for path, change in net.items() if change), key=lambda item: str(item[0])))


@dataclass(frozen=True, slots=True)
class CoordinatorProblem:
    code: str
    root_id: str


@dataclass(slots=True)
class _PendingGroup:
    root_id: str
    directory: Path
    active_paths: dict[Path, bool] = field(default_factory=dict)
    deleted_paths: set[Path] = field(default_factory=set)
    deleted_subtrees: set[Path] = field(default_factory=set)
    moves: dict[tuple[Path, Path], TargetedMove] = field(default_factory=dict)
    file_count_changes: dict[Path, int] = field(default_factory=dict)

    @property
    def entry_count(self) -> int:
        return (
            len(self.active_paths) + len(self.deleted_paths)
            + len(self.deleted_subtrees) + len(self.moves)
        )


@dataclass(slots=True)
class _PendingGroupUpdate:
    """Plan only changed entries so rejected events leave pending work intact."""

    group: _PendingGroup
    path_updates: dict[str, dict[Path, bool]] = field(default_factory=dict)
    active_directory_updates: dict[Path, bool] = field(default_factory=dict)
    moves: dict[tuple[Path, Path], TargetedMove] = field(default_factory=dict)
    file_count_changes: dict[Path, int] = field(default_factory=dict)

    def count_file(self, path: Path, change: int) -> None:
        self.file_count_changes[path] = self.file_count_changes.get(path, 0) + change

    def set_path(self, collection: str, path: Path, present: bool) -> None:
        self.path_updates.setdefault(collection, {})[path] = present

    def set_active_path(self, path: Path, *, is_directory: bool) -> None:
        self.set_path("active_paths", path, True)
        self.active_directory_updates[path] = is_directory

    @property
    def entry_delta(self) -> int:
        return sum(
            int(present) - int(path in getattr(self.group, collection))
            for collection, paths in self.path_updates.items()
            for path, present in paths.items()
        ) + sum(key not in self.group.moves for key in self.moves)

    def apply(self) -> None:
        for collection, paths in self.path_updates.items():
            target = getattr(self.group, collection)
            for path, present in paths.items():
                if collection == "active_paths":
                    if present:
                        target[path] = self.active_directory_updates[path]
                    else:
                        target.pop(path, None)
                elif present:
                    target.add(path)
                else:
                    target.discard(path)
        self.group.moves.update(self.moves)
        for path, change in self.file_count_changes.items():
            net = self.group.file_count_changes.get(path, 0) + change
            if net:
                self.group.file_count_changes[path] = net
            else:
                self.group.file_count_changes.pop(path, None)


class LibraryEventCoordinator:
    """Coordinate bounded event batches, including coalesced moves.

    Each active path, deleted path, deleted subtree, and move counts as one
    entry. A file-typed deletion retained in both deletion sets counts twice.
    ``drain_at_capacity`` makes the bounds lossless batch-flush thresholds;
    otherwise capacity exhaustion retains the legacy overflow signal.
    """

    def __init__(
        self,
        *,
        emit_request: Callable[[TargetedReconciliationRequest], None],
        emit_health_event: Callable[[LibraryEvent], None] | None = None,
        emit_problem: Callable[[CoordinatorProblem], None] | None = None,
        stat_path: Callable[[Path], object] | None = None,
        wait: Callable[[float], None] | None = None,
        max_pending_groups: int = 256,
        max_pending_entries: int = 4096,
        drain_at_capacity: bool = False,
        max_stable_attempts: int = 4,
        stable_sample_interval: float = 0.1,
        debounce_seconds: float = 0.5,
        max_flush_delay_seconds: float = 5.0,
        auto_schedule: bool = False,
        clock: Callable[[], float] | None = None,
        timer_factory: Callable[[float, Callable[[], None]], Timer] | None = None,
    ) -> None:
        self._emit_request = emit_request
        self._stop_event = Event()
        self._emit_health_event = emit_health_event or (lambda _event: None)
        self._emit_problem = emit_problem or (lambda _problem: None)
        self._stat_path = stat_path or Path.stat
        self._wait = wait or self._stop_event.wait
        self._max_pending_groups = max(1, int(max_pending_groups))
        self._max_pending_entries = max(1, int(max_pending_entries))
        self._drain_at_capacity = bool(drain_at_capacity)
        self._max_stable_attempts = max(2, int(max_stable_attempts))
        self._stable_sample_interval = max(0.0, float(stable_sample_interval))
        self._debounce_seconds = max(0.0, float(debounce_seconds))
        self._max_flush_delay_seconds = max(
            self._debounce_seconds,
            float(max_flush_delay_seconds),
        )
        self._auto_schedule = bool(auto_schedule)
        self._clock = clock or monotonic
        self._timer_factory = timer_factory or Timer
        self._pending: dict[tuple[str, Path], _PendingGroup] = {}
        self._pending_entry_count = 0
        self._lock = Lock()
        self._flush_lock = Lock()
        self._timer: Timer | None = None
        self._scheduled_flush_running = False
        self._pending_started_at: float | None = None
        self._stopped = False

    def accept(self, event: LibraryEvent) -> bool:
        if event.kind in {LibraryEventKind.ROOT_UNAVAILABLE, LibraryEventKind.OVERFLOW}:
            self._emit_health_event(event)
            return True
        overflow_events: tuple[LibraryEvent, ...] = ()
        flush_at_capacity = False
        with self._lock:
            if self._stopped:
                return False
            updates: dict[tuple[str, Path], _PendingGroupUpdate] = {}
            if event.kind is LibraryEventKind.MOVED and event.destination is not None:
                self._preserve_replacement_targets(
                    event.destination_root_id or event.root_id,
                    event.destination,
                    updates,
                    is_directory=event.is_directory,
                )
            elif event.kind is not LibraryEventKind.DELETED:
                self._preserve_replacement_targets(
                    event.root_id, event.path, updates, is_directory=event.is_directory,
                )
            self._coalesce(
                self._group_update(updates, event.root_id, event.path.parent), event,
            )
            entry_delta = sum(update.entry_delta for update in updates.values())
            group_delta = sum(
                int(update.group.entry_count + update.entry_delta > 0)
                - int(update.group.entry_count > 0)
                for update in updates.values()
            )
            over_capacity = (
                len(self._pending) + group_delta > self._max_pending_groups
                or self._pending_entry_count + entry_delta > self._max_pending_entries
            )
            flush_at_capacity = over_capacity and self._drain_at_capacity
            if over_capacity and not flush_at_capacity:
                affected_roots = {event.root_id: event.path.parent}
                if event.kind is LibraryEventKind.MOVED and event.destination is not None:
                    affected_roots[
                        event.destination_root_id or event.root_id
                    ] = event.destination.parent
                overflow_events = tuple(
                    LibraryEvent(
                        LibraryEventKind.OVERFLOW, root_id, path,
                        observed_at=event.observed_at,
                    )
                    for root_id, path in affected_roots.items()
                )
            else:
                for group_key, update in updates.items():
                    update.apply()
                    if update.group.entry_count:
                        self._pending[group_key] = update.group
                    else:
                        self._pending.pop(group_key, None)
                self._pending_entry_count += entry_delta
                if self._auto_schedule and not flush_at_capacity:
                    self._schedule_flush_locked()
                if not flush_at_capacity:
                    return True
        for overflow_event in overflow_events:
            self._emit_health_event(overflow_event)
        if overflow_events:
            return False
        if flush_at_capacity:
            self.flush()
        return True

    def _group_update(self, updates, root_id: str, directory: Path) -> _PendingGroupUpdate:
        group_key = (root_id, directory)
        if group_key not in updates:
            group = self._pending.get(group_key)
            updates[group_key] = _PendingGroupUpdate(
                group if group is not None else _PendingGroup(root_id, directory)
            )
        return updates[group_key]

    def _preserve_replacement_targets(
        self, root_id: str, live_path: Path, updates, *, is_directory: bool,
    ) -> None:
        for group in self._pending.values():
            if group.root_id != root_id:
                continue
            # A replacement may change file/directory type or omit old children.
            # Retain deletion scopes; reconciliation excludes only actual live
            # files from the same mutation, including Windows' ambiguous deletes.
            if (
                live_path in group.deleted_paths or live_path in group.deleted_subtrees
                or any(parent in group.deleted_subtrees for parent in live_path.parents)
            ):
                self._group_update(updates, root_id, group.directory).set_active_path(
                    live_path, is_directory=is_directory,
                )

    def _coalesce(self, update: _PendingGroupUpdate, event: LibraryEvent) -> None:
        # A file's own event changes its folder's stored file count; a folder's never does (a deleted or
        # moved folder's rows are replaced, a folder that appears is walked).
        if not event.is_directory:
            if event.kind is LibraryEventKind.CREATED:
                update.count_file(event.path, 1)
            elif event.kind is LibraryEventKind.DELETED:
                update.count_file(event.path, -1)
            elif event.kind is LibraryEventKind.MOVED and event.destination is not None:
                update.count_file(event.path, -1)
                update.count_file(event.destination, 1)
        if event.kind is LibraryEventKind.DELETED:
            update.set_path("active_paths", event.path, False)
            if event.is_directory:
                update.set_path("deleted_subtrees", event.path, True)
            else:
                update.set_path("deleted_paths", event.path, True)
                # Windows watchdog can emit FileDeletedEvent for a directory
                # because the path no longer exists when it is classified.
                # Treat the path as a possible subtree as well. The persistence
                # predicate uses a separator boundary, so ordinary file paths
                # cannot stale similarly prefixed siblings.
                update.set_path("deleted_subtrees", event.path, True)
            return
        if event.kind is LibraryEventKind.MOVED and event.destination is not None:
            update.set_path("active_paths", event.path, False)
            move = TargetedMove(
                event.path,
                event.destination,
                event.root_id,
                event.destination_root_id or event.root_id,
                event.is_directory,
            )
            update.moves[(move.source, move.destination)] = move
            return
        update.set_active_path(event.path, is_directory=event.is_directory)

    def _schedule_flush_locked(self) -> None:
        if self._stopped or self._scheduled_flush_running:
            return
        now = self._clock()
        if self._pending_started_at is None:
            self._pending_started_at = now
        maximum_delay_remaining = max(
            0.0,
            self._max_flush_delay_seconds - (now - self._pending_started_at),
        )
        if self._timer is not None:
            self._timer.cancel()
        timer: Timer | None = None

        def run_scheduled_flush() -> None:
            assert timer is not None
            self._run_scheduled_flush(timer)

        timer = self._timer_factory(
            min(self._debounce_seconds, maximum_delay_remaining),
            run_scheduled_flush,
        )
        timer.daemon = True
        self._timer = timer
        timer.start()

    def _run_scheduled_flush(self, timer: Timer) -> None:
        with self._lock:
            if self._stopped or self._timer is not timer:
                return
            self._timer = None
            self._scheduled_flush_running = True
        try:
            self.flush()
        finally:
            with self._lock:
                self._scheduled_flush_running = False
                if self._pending and not self._stopped:
                    self._schedule_flush_locked()

    def flush(self) -> None:
        with self._flush_lock:
            with self._lock:
                pending = list(self._pending.values())
                self._pending.clear()
                self._pending_entry_count = 0
                timer = self._timer
                self._timer = None
                self._pending_started_at = None
            if timer is not None:
                timer.cancel()
            dispositions = self._stable_dispositions(pending)
            live_targets: dict[str, dict[Path, bool]] = {}
            for group in pending:
                for path, is_directory in group.active_paths.items():
                    if dispositions.get(path) != "deleted":
                        targets = live_targets.setdefault(group.root_id, {})
                        targets[path] = targets.get(path, False) or is_directory
                for move in group.moves.values():
                    if dispositions.get(move.destination) != "deleted":
                        targets = live_targets.setdefault(move.destination_root_id, {})
                        targets[move.destination] = targets.get(move.destination, False) or move.is_directory
            for group in sorted(
                pending,
                key=lambda item: (item.root_id, str(item.directory).casefold()),
            ):
                self._emit_group(group, dispositions, live_targets.get(group.root_id, {}))

    def _emit_group(
        self, group: _PendingGroup, dispositions: dict[Path, str], live_targets: dict[Path, bool],
    ) -> None:
        if self._stop_event.is_set():
            return
        ready: set[Path] = set()
        deleted = set(group.deleted_paths)
        deleted_subtrees = set(group.deleted_subtrees)
        for path in sorted(group.active_paths, key=lambda value: str(value).casefold()):
            if self._stop_event.is_set():
                return
            disposition = dispositions[path]
            if disposition == "ready":
                ready.add(path)
            elif disposition == "deleted":
                deleted.add(path)

        ready_moves = []
        for move in sorted(
            group.moves.values(),
            key=lambda value: (str(value.source).casefold(), str(value.destination).casefold()),
        ):
            if self._stop_event.is_set():
                return
            disposition = dispositions[move.destination]
            if disposition == "ready":
                ready_moves.append(move)
            elif disposition == "deleted":
                if move.is_directory:
                    deleted_subtrees.add(move.source)
                else:
                    deleted.add(move.source)
        # A later move/recreation can make an earlier move's source live again.
        # Include that final live scope in every overlapping destructive request,
        # so persistence's same-mutation active-path exclusion protects it.
        destructive = {(path, False) for path in deleted}
        destructive.update((path, True) for path in deleted_subtrees)
        destructive.update((move.source, move.is_directory) for move in ready_moves)
        preserved_subtrees: set[Path] = set()
        for path, is_directory in live_targets.items():
            if self._stop_event.is_set():
                return
            for deleted_path, is_subtree in destructive:
                if path == deleted_path or is_subtree and deleted_path in path.parents:
                    overlap = path
                    preserve_subtree = is_directory
                elif is_directory and path in deleted_path.parents:
                    # Expand only the intersection, never the entire live ancestor.
                    overlap = deleted_path
                    preserve_subtree = True
                else:
                    continue
                if dispositions.get(path) != "ready":
                    return
                if preserve_subtree:
                    preserved_subtrees.add(overlap)
                else:
                    ready.add(overlap)
        if self._stop_event.is_set() or (
            not ready and not deleted and not deleted_subtrees and not ready_moves
        ):
            return
        self._emit_request(
            TargetedReconciliationRequest(
                root_id=group.root_id,
                paths=frozenset(ready),
                deleted_paths=frozenset(deleted),
                deleted_subtrees=frozenset(deleted_subtrees),
                moves=tuple(ready_moves),
                preserved_subtrees=frozenset(preserved_subtrees),
                file_count_changes=merge_file_count_changes(tuple(group.file_count_changes.items())),
            )
        )

    def _stable_dispositions(self, groups: list[_PendingGroup]) -> dict[Path, str]:
        # One filesystem target can appear in several ancestor groups or moves.
        # Sample it once per round while retaining every affected root.
        target_roots: dict[Path, set[str]] = {}
        for group in groups:
            for path in group.active_paths:
                target_roots.setdefault(path, set()).add(group.root_id)
            for move in group.moves.values():
                target_roots.setdefault(move.destination, set()).update(
                    (move.source_root_id, move.destination_root_id)
                )
        previous: dict[Path, tuple[int, int] | None] = dict.fromkeys(
            sorted(target_roots, key=lambda path: str(path).casefold())
        )
        dispositions: dict[Path, str] = {}
        for attempt in range(self._max_stable_attempts):
            for path in tuple(previous):
                if self._stop_event.is_set():
                    return {}
                try:
                    current = _stat_signature(self._stat_path(path))
                except FileNotFoundError:
                    dispositions[path] = "deleted"
                    del previous[path]
                    continue
                except (OSError, PermissionError):
                    current = None
                if current is not None and current == previous[path]:
                    if self._stop_event.is_set():
                        return {}
                    dispositions[path] = "ready"
                    del previous[path]
                else:
                    previous[path] = current
            if not previous or self._stop_event.is_set():
                break
            if attempt + 1 < self._max_stable_attempts:
                self._wait(self._stable_sample_interval)
        failed_roots = {root_id for path in previous for root_id in target_roots[path]}
        for affected_root_id in sorted(failed_roots):
            if self._stop_event.is_set():
                return {}
            self._emit_problem(
                CoordinatorProblem("stable_write_unavailable", affected_root_id)
            )
        dispositions.update((path, "problem") for path in previous)
        return dispositions

    def stop(self) -> bool:
        with self._lock:
            if self._stopped:
                return False
            self._stopped = True
            self._stop_event.set()
            self._pending.clear()
            self._pending_entry_count = 0
            timer = self._timer
            self._timer = None
            self._pending_started_at = None
        if timer is not None:
            timer.cancel()
        return True


def _stat_signature(value: object) -> tuple[int, int]:
    try:
        # os.stat_result is also a tuple, whose first fields are mode and inode.
        return int(getattr(value, "st_size")), int(getattr(value, "st_mtime_ns"))
    except AttributeError:
        if isinstance(value, tuple) and len(value) >= 2:
            return int(value[0]), int(value[1])
        raise
