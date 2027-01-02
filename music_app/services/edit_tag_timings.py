from __future__ import annotations

import gc
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from math import isfinite
from threading import Lock
from time import perf_counter, process_time, thread_time


_EDIT_TAG_PHASES = frozenset({
    # Before the pipeline: the route's History scope and body reads, then the checks before the reservation.
    "history_scope",
    "payload_read",
    "request_preparation",
    "reservation_wait",
    # Under the reservation, before anything is written: the edited albums' stored entries, the edit's own checks,
    # and whether the save joins albums this account rates differently.
    "edit_state_read",
    "edit_validation",
    "rating_question",
    "intent_prepare",
    "media_writes",
    "files_verified_checkpoint",
    "postgres_commit",
    "runtime_reconciliation",
    "history_publication",
    "event_publication",
    "canonical_album_lookup",
    "problematic_album_lookup",
    "response_construction",
    # After the save task logged its line (the route logs these in a line of their own).
    "problematic_origin_album",
    "committed_folds",
})
_POOL_EVENTS = frozenset({"acquired", "released", "timeout"})
_POOL_WORKLOADS = frozenset({"browse", "default"})
_COUNT_LIMIT = 1_000_000


# Garbage-collector pauses, for the save-timings diagnostics only (FTC-TAGS-031P: the first save after start was
# slower in every stage, with one pure-Python stage 200x slower). [gen2 ms, gen2 passes, gen0/gen1 ms]. The hook
# does two clock reads and one add per collection, allocates nothing per object and writes nothing; a collection
# runs and stops on one thread and the collector is not re-entrant, so one start slot is enough.
_GC_TOTALS: list[float] = [0.0, 0, 0.0]
_GC_STARTED: list[float] = [0.0]
_GC_PHASE_PREFIX = "gc."


def _observe_gc_pause(phase: str, info: dict) -> None:
    if phase == "start":
        _GC_STARTED[0] = perf_counter()
        return
    elapsed_ms = (perf_counter() - _GC_STARTED[0]) * 1000
    if info["generation"] == 2:
        _GC_TOTALS[0] += elapsed_ms
        _GC_TOTALS[1] += 1
    else:
        _GC_TOTALS[2] += elapsed_ms


def register_gc_pause_observer() -> None:
    """Idempotent: one hook for the process."""
    if _observe_gc_pause not in gc.callbacks:
        gc.callbacks.append(_observe_gc_pause)


def gc_pause_totals() -> tuple[float, int, float]:
    return _GC_TOTALS[0], int(_GC_TOTALS[1]), _GC_TOTALS[2]


def _gc_pause_since(before: tuple[float, int, float]) -> dict[str, float | int]:
    """The collections since ``before``, or nothing when none ran."""
    gen2_ms, gen2_passes, gen01_ms = gc_pause_totals()
    if gen2_passes == before[1] and gen01_ms == before[2]:
        return {}
    return {
        "gen2": round(gen2_ms - before[0], 2), "gen2_passes": gen2_passes - before[1],
        "gen0_1": round(gen01_ms - before[2], 2),
    }


def _bounded_nonnegative_float(value: object) -> float | None:
    try:
        normalized = float(value)
    except (TypeError, ValueError):
        return None
    if not isfinite(normalized):
        return None
    return max(normalized, 0.0)


def _bounded_nonnegative_int(value: object) -> int | None:
    normalized = _bounded_nonnegative_float(value)
    if normalized is None:
        return None
    return min(int(normalized), _COUNT_LIMIT)


class EditTagTimingRecorder:
    def __init__(
        self,
        operation_id: str,
        *,
        clock: Callable[[], float] = perf_counter,
    ) -> None:
        self._operation_id = str(operation_id or "")
        self._clock = clock
        self._lock = Lock()
        self._phase_timings_ms: dict[str, float] = {}
        # CPU time beside each measured phase's wall time (FTC-TAGS-032P: one save stretched in every phase at once).
        # Wall far above both says the process was off CPU; process near wall with thread low says another thread
        # of this process ran. A phase that hands work to a pool (media writes) shows low thread CPU by design.
        # Windows counts both clocks in scheduler ticks (about 15.6 ms).
        self._phase_cpu_ms: dict[str, dict[str, float]] = {}
        self._pool_lease_timings_ms: dict[str, dict[str, float]] = {}
        self._pool_lease_counts: dict[str, dict[str, int]] = {}
        self._pool_available_observed_workloads: set[str] = set()
        self._postgres_commit_stages_ms: dict[str, float] = {}
        self._media_write_stages_ms: dict[str, dict[str, float]] = {}
        self._gc_pause_by_step: dict[str, dict[str, float | int]] = {}
        register_gc_pause_observer()
        self._gc_before = gc_pause_totals()

    @contextmanager
    def measure(self, phase: str) -> Iterator[None]:
        started_at = self._clock()
        thread_started, process_started = thread_time(), process_time()
        gc_before = gc_pause_totals()
        try:
            yield
        finally:
            self.record(phase, (self._clock() - started_at) * 1000)
            with self._lock:
                cpu = self._phase_cpu_ms.setdefault(str(phase).strip(), {"thread": 0.0, "process": 0.0})
                cpu["thread"] += (thread_time() - thread_started) * 1000
                cpu["process"] += (process_time() - process_started) * 1000
            if pause := _gc_pause_since(gc_before):
                with self._lock:
                    self._gc_pause_by_step[phase] = pause

    def record(self, phase: str, elapsed_ms: float) -> None:
        normalized_phase = str(phase or "").strip()
        if normalized_phase not in _EDIT_TAG_PHASES:
            raise ValueError(f"Unsupported Edit Tags timing phase: {normalized_phase}")
        normalized_elapsed = _bounded_nonnegative_float(elapsed_ms)
        if normalized_elapsed is None:
            raise ValueError("Edit Tags timing must be finite.")
        with self._lock:
            self._phase_timings_ms[normalized_phase] = (
                self._phase_timings_ms.get(normalized_phase, 0.0)
                + normalized_elapsed
            )

    def record_postgres_commit_stages(self, stages: Mapping[str, float]) -> None:
        with self._lock:
            for stage, elapsed_ms in stages.items():
                if str(stage).startswith(_GC_PHASE_PREFIX):
                    self._gc_pause_by_step[f"postgres_commit.{str(stage)[len(_GC_PHASE_PREFIX):]}"] = {
                        "ms": round(float(elapsed_ms), 2),
                    }
                    continue
                normalized = _bounded_nonnegative_float(elapsed_ms)
                if normalized is not None:
                    self._postgres_commit_stages_ms[str(stage)] = (
                        self._postgres_commit_stages_ms.get(str(stage), 0.0) + normalized
                    )

    def record_media_write_files(self, files: Iterable[Mapping[str, float]]) -> None:
        """The steps of each file's tag write (FTC-TAGS-032P). The writer threads overlap, so the sums over all
        files can exceed the media_writes phase; the slowest file's own steps cannot."""
        files = list(files)
        if not files:
            return
        sums: dict[str, float] = {}
        for stages in files:
            for stage, elapsed_ms in stages.items():
                sums[stage] = sums.get(stage, 0.0) + elapsed_ms
        with self._lock:
            self._media_write_stages_ms = {
                "slowest_file": dict(max(files, key=lambda stages: stages.get("total", 0.0))),
                "all_files": sums,
            }

    def observe_pool_lease(
        self,
        event: str,
        payload: Mapping[str, object],
    ) -> None:
        normalized_event = str(event or "").strip()
        if normalized_event not in _POOL_EVENTS:
            return
        workload = str(payload.get("workload") or "").strip()
        if workload not in _POOL_WORKLOADS:
            workload = "other"

        with self._lock:
            timings = self._pool_lease_timings_ms.setdefault(
                workload,
                {"held_ms": 0.0, "wait_ms": 0.0},
            )
            for key in ("held_ms", "wait_ms"):
                value = _bounded_nonnegative_float(payload.get(key))
                if value is not None:
                    timings[key] += value

            counts = self._pool_lease_counts.setdefault(
                workload,
                {
                    "acquired": 0,
                    "pool_available_min": 0,
                    "pool_size_max": 0,
                    "released": 0,
                    "requests_waiting_max": 0,
                    "timeout": 0,
                },
            )
            counts[normalized_event] = min(
                counts[normalized_event] + 1,
                _COUNT_LIMIT,
            )
            pool_size = _bounded_nonnegative_int(payload.get("pool_size"))
            if pool_size is not None:
                counts["pool_size_max"] = max(counts["pool_size_max"], pool_size)
            pool_available = _bounded_nonnegative_int(payload.get("pool_available"))
            if pool_available is not None:
                if workload in self._pool_available_observed_workloads:
                    counts["pool_available_min"] = min(
                        counts["pool_available_min"], pool_available
                    )
                else:
                    counts["pool_available_min"] = pool_available
                    self._pool_available_observed_workloads.add(workload)
            requests_waiting = _bounded_nonnegative_int(payload.get("requests_waiting"))
            if requests_waiting is not None:
                counts["requests_waiting_max"] = max(
                    counts["requests_waiting_max"],
                    requests_waiting,
                )

    def gc_pause_report(self) -> dict[str, object]:
        """The collections this save overlapped (process-wide, so another request's collection counts too),
        and the phases and commit stages they fell in; empty when none ran."""
        with self._lock:
            by_step = dict(self._gc_pause_by_step)
        report: dict[str, object] = dict(_gc_pause_since(self._gc_before))
        if by_step:
            report["steps"] = by_step
        return report

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return {
                "operation_id": self._operation_id,
                "phase_timings_ms": {
                    phase: round(elapsed_ms, 2)
                    for phase, elapsed_ms in self._phase_timings_ms.items()
                },
                "postgres_commit_stages_ms": {
                    stage: round(elapsed_ms, 2)
                    for stage, elapsed_ms in self._postgres_commit_stages_ms.items()
                },
                "media_write_stages_ms": {
                    scope: {stage: round(elapsed_ms, 2) for stage, elapsed_ms in stages.items()}
                    for scope, stages in self._media_write_stages_ms.items()
                },
                "phase_cpu_ms": {
                    phase: {clock: round(elapsed_ms, 2) for clock, elapsed_ms in cpu.items()}
                    for phase, cpu in self._phase_cpu_ms.items()
                },
                "pool_lease_timings_ms": {
                    workload: {
                        key: round(value, 2)
                        for key, value in timings.items()
                    }
                    for workload, timings in self._pool_lease_timings_ms.items()
                },
                "pool_lease_counts": {
                    workload: dict(counts)
                    for workload, counts in self._pool_lease_counts.items()
                },
            }


_PERSISTENCE_STAGES: ContextVar[dict[str, float] | None] = ContextVar(
    "edit_tag_persistence_stages", default=None,
)


@contextmanager
def collect_persistence_stages() -> Iterator[dict[str, float]]:
    """Collect `persistence_stage` timings recorded on this thread."""
    stages: dict[str, float] = {}
    token = _PERSISTENCE_STAGES.set(stages)
    try:
        yield stages
    finally:
        _PERSISTENCE_STAGES.reset(token)


@contextmanager
def persistence_stage(name: str) -> Iterator[None]:
    """Time one step of a tag save: of its Postgres transaction or of one file's write; free when unobserved."""
    stages = _PERSISTENCE_STAGES.get()
    if stages is None:
        yield
        return
    started_at = perf_counter()
    gc_before = gc_pause_totals()
    try:
        yield
    finally:
        stages[name] = stages.get(name, 0.0) + (perf_counter() - started_at) * 1000
        if pause := _gc_pause_since(gc_before):
            stages[_GC_PHASE_PREFIX + name] = pause["gen2"] + pause["gen0_1"]


def record_persistence_stage(name: str, elapsed_ms: float) -> None:
    """A step whose time is known only after it, such as the database's own; free when unobserved."""
    stages = _PERSISTENCE_STAGES.get()
    if stages is not None:
        stages[name] = stages.get(name, 0.0) + elapsed_ms


@contextmanager
def file_write_step(name: str, *, file_unchanged: bool = True) -> Iterator[None]:
    """`persistence_stage` for a step of one file's tag write. An error carries the step and whether the file still
    held its old tags when the step began: the writer tries again only then."""
    try:
        with persistence_stage(name):
            yield
    except Exception as exc:
        exc.tag_write_step, exc.file_unchanged = name, file_unchanged
        raise


def persistence_lap():
    """A lap timer over `persistence_stage`'s collector: each call records the time since the previous one
    under its name. Free when unobserved (it returns a no-op)."""
    stages = _PERSISTENCE_STAGES.get()
    if stages is None:
        return lambda _name: None
    last = [perf_counter()]

    def lap(name: str) -> None:
        now = perf_counter()
        stages[name] = stages.get(name, 0.0) + (now - last[0]) * 1000
        last[0] = now

    return lap
