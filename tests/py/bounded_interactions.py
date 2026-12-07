"""Deterministic operation counters for backend bounded-interaction contracts.

Tests wrap real collaborators (connections, pools, builders, filesystem and
media seams) so the work an interaction performs is counted, not assumed.
Production code carries no counters.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, fields
from pathlib import Path

REGISTRY_PATH = Path(__file__).resolve().parents[1] / "ci" / "bounded-interactions.json"
EVIDENCE_ENV = "BOUNDED_INTERACTION_EVIDENCE"


@dataclass
class OperationCounts:
    sql_statements: int = 0
    returned_rows: int = 0
    affected_rows: int = 0
    pool_leases: int = 0
    pool_lease_ms: float = 0.0
    leases_held_across_io: int = 0
    builder_calls: int = 0
    candidate_rows: int = 0
    membership_rows: int = 0
    filesystem_enumerations: int = 0
    stat_calls: int = 0
    # `Path.resolve` and `os.path.realpath`: each can ask the filesystem once
    # per path component (slow on a network drive).
    path_resolves: int = 0
    open_calls: int = 0
    media_parses: int = 0
    queue_claims: int = 0
    generation_changes: int = 0
    invalidations: int = 0
    replay_passes: int = 0
    serialized_rows: int = 0
    serialized_bytes: int = 0
    unrelated_reads: int = 0
    unrelated_writes: int = 0
    # Calls to an external provider such as Last.fm, database transactions committed,
    # and wake-ups sent to a background worker.
    provider_calls: int = 0
    transactions: int = 0
    worker_wakes: int = 0
    # Time a request spent waiting for a lock another transaction holds (a held inventory publication):
    # 6.5's ruling allows no unbounded wait on a request (deadlock part 3).
    lock_wait_ms: float = 0.0
    # Rows a read of the pending ignored-repair intents returned: only the intents its own rows name
    # (plus any pending replacement of every rule), never the whole table (6.5, deadlock part 3).
    pending_intent_rows: int = 0
    # Statements the response boundary runs to name a response's track paths (publish_track_references): bounded
    # apart from the route's own reads, since every response that carries track paths pays them.
    track_reference_statements: int = 0

    def count(self, field_name: str, amount: int | float = 1) -> None:
        if field_name not in _FIELD_NAMES:
            raise AttributeError(f"unknown operation counter {field_name}")
        setattr(self, field_name, getattr(self, field_name) + amount)

    def serialize(self, payload: object, *, rows: int) -> bytes:
        """Counts the serialized response a route would send."""
        body = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
        self.serialized_rows += rows
        self.serialized_bytes += len(body)
        return body


_FIELD_NAMES = frozenset(field.name for field in fields(OperationCounts))


def _statement(query, params) -> tuple:
    # Some drivers reject an explicit None parameter set.
    return (query,) if params is None else (query, params)


class CountingCursor:
    def __init__(self, cursor, counts: OperationCounts):
        self._cursor = cursor
        self._counts = counts

    def execute(self, query, params=None, *args, **kwargs):
        self._counts.sql_statements += 1
        result = self._cursor.execute(*_statement(query, params), *args, **kwargs)
        self._count_affected()
        return self if result is self._cursor or result is None else result

    def executemany(self, query, params_seq, *args, **kwargs):
        params_seq = list(params_seq)
        self._counts.sql_statements += len(params_seq)
        result = self._cursor.executemany(query, params_seq, *args, **kwargs)
        self._count_affected()
        return result

    def _count_affected(self) -> None:
        rowcount = getattr(self._cursor, "rowcount", -1)
        if getattr(self._cursor, "description", None) is None and isinstance(rowcount, int) and rowcount > 0:
            self._counts.affected_rows += rowcount

    def fetchone(self):
        row = self._cursor.fetchone()
        if row is not None:
            self._counts.returned_rows += 1
        return row

    def fetchmany(self, *args, **kwargs):
        rows = self._cursor.fetchmany(*args, **kwargs)
        self._counts.returned_rows += len(rows)
        return rows

    def fetchall(self):
        rows = self._cursor.fetchall()
        self._counts.returned_rows += len(rows)
        return rows

    def __iter__(self):
        for row in self._cursor:
            self._counts.returned_rows += 1
            yield row

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        close = getattr(self._cursor, "__exit__", None)
        return close(*exc) if close else None

    def __getattr__(self, name):
        return getattr(self._cursor, name)


class CountingConnection:
    """Delegates to a real connection while counting statements and rows."""

    def __init__(self, connection, counts: OperationCounts):
        self._connection = connection
        self._counts = counts

    def cursor(self, *args, **kwargs):
        return CountingCursor(self._connection.cursor(*args, **kwargs), self._counts)

    def execute(self, query, params=None, *args, **kwargs):
        self._counts.sql_statements += 1
        cursor = self._connection.execute(*_statement(query, params), *args, **kwargs)
        counted = CountingCursor(cursor, self._counts)
        counted._count_affected()
        return counted

    def __enter__(self):
        self._connection.__enter__()
        return self

    def __exit__(self, *exc):
        return self._connection.__exit__(*exc)

    def __getattr__(self, name):
        return getattr(self._connection, name)


class LeaseTracker:
    """Counts pool leases and any lease still held when blocking I/O starts."""

    def __init__(self, counts: OperationCounts, clock: Callable[[], float]):
        self._counts = counts
        self._clock = clock
        self._open: list[float] = []

    @contextlib.contextmanager
    def lease(self):
        self._counts.pool_leases += 1
        started = self._clock()
        self._open.append(started)
        try:
            yield
        finally:
            self._open.remove(started)
            self._counts.pool_lease_ms += (self._clock() - started) * 1000

    def blocking_io(self) -> None:
        """Call from a media, provider, or filesystem seam."""
        self._counts.leases_held_across_io += len(self._open)


def _check_budgets(interaction_id: str, label: str, size: int, counts: OperationCounts, budgets: Mapping[str, float]) -> list[str]:
    violations = []
    values = asdict(counts)
    for metric, budget in budgets.items():
        if metric not in values:
            violations.append(f"{interaction_id}: unknown budget metric {metric}")
        elif values[metric] > budget:
            violations.append(
                f"{interaction_id}: {metric}={values[metric]} at cardinality {size} ({label}) exceeds budget {budget}"
                f"{_thread_breakdown(counts, metric)}"
            )
    return violations


def _thread_breakdown(counts: OperationCounts, metric: str) -> str:
    threads = getattr(counts, "by_thread", {}).get(metric)
    return f" (by thread: {', '.join(f'{name}={count}' for name, count in sorted(threads.items()))})" if threads else ""


@functools.cache
def _checked_in_entries() -> dict[str, Mapping[str, object]]:
    registry = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    return {entry["id"]: entry for entry in registry["interactions"]}


def _registry_mismatches(
    interaction_id: str,
    actual: Mapping[str, object],
    registry: Mapping[str, object] | None,
) -> list[str]:
    """A contract is measured under a registered interaction id and must measure
    exactly the cardinalities, budgets, and growth the registry declares for it.
    An unknown id is an error: a contract never proves an entry it does not name."""
    if registry is None:
        entry = _checked_in_entries().get(interaction_id)
    else:
        entry = next((item for item in registry["interactions"] if item["id"] == interaction_id), None)
    if entry is None:
        return [f"{interaction_id}: measured id is not a registered interaction"]
    cardinalities = entry.get("cardinalities") or {}
    declared_growth = entry.get("growth")
    expected = {
        "small": cardinalities.get("small"),
        "large": cardinalities.get("production"),
        "budgets": entry.get("budgets"),
        "growth": None if declared_growth is None else (declared_growth.get("metric"), declared_growth.get("largeMinusSmallMax")),
    }
    return [
        f"{interaction_id}: {key} {actual[key]!r} differs from the registry's {expected[key]!r}"
        for key in expected
        if actual[key] != expected[key]
    ]


# 6.5 (11-24): a contract for a Problematic Files route or the index's own work measures the server's path, the
# persisted index. tests/py/conftest.py switches the index off for every other test, so such a contract must
# switch it on (ALBUM_HAVEN_PROBLEMATIC_INDEX_ENABLED); each one also asserts what it read came from the index.
PROBLEMATIC_INDEX_CONTRACT_PREFIXES = (
    "py:routes/api_read_asgi_routes.py#utilities_problematic_file",
    "py:services/problematic_index.py#",
)


def _problematic_index_mismatches(interaction_id: str) -> list[str]:
    if not interaction_id.startswith(PROBLEMATIC_INDEX_CONTRACT_PREFIXES):
        return []
    enabled = os.environ.get("ALBUM_HAVEN_PROBLEMATIC_INDEX_ENABLED", "1").strip().casefold()
    if enabled in {"0", "false", "no"}:
        return [f"{interaction_id}: measured with the Problematic Files index off; the server reads the index"]
    return []


def measure_scale_pair(
    *,
    interaction_id: str,
    small: int,
    large: int,
    run: Callable[[int], OperationCounts],
    budgets: Mapping[str, float],
    growth: tuple[str, float] | None = None,
    registry: Mapping[str, object] | None = None,
) -> tuple[OperationCounts, OperationCounts]:
    """Runs one interaction at two cardinalities; enforces budgets and growth."""
    if not (0 < small < large):
        raise ValueError(f"{interaction_id}: scale pair needs 0 < small < large")
    actual = {"small": small, "large": large, "budgets": dict(budgets), "growth": None if growth is None else tuple(growth)}
    mismatches = [*_registry_mismatches(interaction_id, actual, registry), *_problematic_index_mismatches(interaction_id)]
    if mismatches:
        raise AssertionError("\n".join(mismatches))
    small_counts = run(small)
    large_counts = run(large)
    violations = [
        *_check_budgets(interaction_id, "small", small, small_counts, budgets),
        *_check_budgets(interaction_id, "large", large, large_counts, budgets),
    ]
    if growth is not None:
        metric, allowed = growth
        delta = getattr(large_counts, metric) - getattr(small_counts, metric)
        if delta > allowed:
            violations.append(
                f"{interaction_id}: {metric} grew from {getattr(small_counts, metric)} at {small} "
                f"to {getattr(large_counts, metric)} at {large}{_thread_breakdown(large_counts, metric)}; "
                f"allowed growth {allowed}"
            )
    if violations:
        raise AssertionError("\n".join(violations))
    if registry is None:
        _record_measured_id(interaction_id)
    return small_counts, large_counts


@dataclass(frozen=True)
class WriteFootprint:
    """What one save, watcher pass or publication wrote to (and read from) Postgres
    (measured by `tests/py/postgres_write_footprint.py`)."""

    max_row_bytes: int
    wal_bytes: int
    widest_table: str = ""
    rows_written: int = 0
    # Rows written to pg_class, pg_attribute, pg_type, pg_depend and pg_index.
    catalog_writes: int = 0
    # Shared buffers hit or read in the application schemas' tables, indexes and TOAST.
    buffer_reads: int = 0


# A write must not widen, log or read more as unrelated albums grow. The grace
# covers what differs between two equal writes at different library sizes:
# wider numbers in JSON counters, a B-tree page split or two, one more index
# level per lookup.
WRITE_FOOTPRINT_GRACE = {"max_row_bytes": 64, "wal_bytes": 16 * 1024, "buffer_reads": 64}
# WAL grows from 20 albums only because nearly empty pages log small full-page
# images; from 2,000 albums on, the pages a save first touches are full. WAL is
# therefore compared from 2,000 to 14,673 albums and capped absolutely at 2,000.
WAL_CEILING_ALBUMS = 2_000
WAL_GROWTH_ALBUMS = (2_000, 14_673)


def write_footprint_violations(
    contract: str,
    footprints: Mapping[int, WriteFootprint],
    *,
    wal_ceiling: int | None = None,
    bounded_reads: bool = False,
) -> list[str]:
    """`footprints` maps a library size (albums) to what the contract wrote there.

    - No catalog rows (temporary tables or other DDL) at any size.
    - Row width stays flat from the smallest to the largest size.
    - WAL stays under `wal_ceiling` at `WAL_CEILING_ALBUMS`, and flat across
      `WAL_GROWTH_ALBUMS` when both were measured.
    - With `bounded_reads`, shared-buffer reads stay flat between the two largest sizes.
    """
    sizes = sorted(footprints)
    if len(sizes) < 2 or sizes[0] <= 0:
        raise ValueError(f"{contract}: write footprint needs two positive library sizes")
    violations = [
        f"{contract}: catalog_writes={footprints[size].catalog_writes} at {size}; a save writes no catalog rows"
        for size in sizes
        if footprints[size].catalog_writes
    ]

    def growth(metric: str, before_size: int, after_size: int) -> None:
        before, after = getattr(footprints[before_size], metric), getattr(footprints[after_size], metric)
        allowed = WRITE_FOOTPRINT_GRACE[metric]
        if after - before > allowed:
            where = f" (widest row in {footprints[after_size].widest_table})" if metric == "max_row_bytes" else ""
            violations.append(
                f"{contract}: {metric} grew from {before} at {before_size} to {after} at {after_size}{where}; "
                f"allowed growth {allowed}"
            )

    growth("max_row_bytes", sizes[0], sizes[-1])
    if wal_ceiling is not None and WAL_CEILING_ALBUMS in footprints:
        measured = footprints[WAL_CEILING_ALBUMS].wal_bytes
        if measured > wal_ceiling:
            violations.append(f"{contract}: wal_bytes={measured} at {WAL_CEILING_ALBUMS} exceeds the ceiling {wal_ceiling}")
    if all(size in footprints for size in WAL_GROWTH_ALBUMS):
        growth("wal_bytes", *WAL_GROWTH_ALBUMS)
    if bounded_reads:
        growth("buffer_reads", sizes[-2], sizes[-1])
    return violations


def _record_measured_id(interaction_id: str) -> None:
    """Under the gate runner, records which test measured which id so the runner
    can prove each contract entry's own test measured it."""
    evidence = os.environ.get(EVIDENCE_ENV)
    if not evidence:
        return
    # "tests/py/test_x.py::test_name[param] (call)" -> "test_name"
    current = os.environ.get("PYTEST_CURRENT_TEST", "")
    test = current.rsplit(" ", 1)[0].split("::")[-1].split("[", 1)[0] or None
    with open(evidence, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"id": interaction_id, "test": test}) + "\n")


def assert_plateau(samples: Iterable[float], *, warmup_samples: int = 0, max_increase_after_warmup: float = 0, label: str = "retained resources") -> float:
    """Repeated stable cycles must stop producing work after warm-up."""
    values = list(samples)
    if len(values) <= warmup_samples + 1:
        raise ValueError(f"{label}: plateau needs more samples than the {warmup_samples}-sample warm-up")
    settled = values[warmup_samples:]
    increase = max(settled) - settled[0]
    if increase > max_increase_after_warmup:
        raise AssertionError(f"{label}: retained growth of {increase} after warm-up (samples {settled}); allowed {max_increase_after_warmup}")
    return increase


def explain_actual_rows(connection, query: str, params=None, *, relations: Iterable[str] | None = None) -> int:
    """Sums actual rows produced by plan nodes, optionally for named relations.

    Pass only connections from the isolated-database fixtures: EXPLAIN ANALYZE
    executes the query.
    """
    wanted = set(relations or ())
    with connection.cursor() as cursor:
        cursor.execute(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {query}", params)
        document = cursor.fetchone()[0]
    plan = (json.loads(document) if isinstance(document, str) else document)[0]["Plan"]

    def visit(node: Mapping[str, object]) -> int:
        own = 0
        if not wanted or node.get("Relation Name") in wanted:
            own = int(node.get("Actual Rows", 0)) * int(node.get("Actual Loops", 1))
        return own + sum(visit(child) for child in node.get("Plans", ()))

    return visit(plan)
