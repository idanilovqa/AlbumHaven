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
import re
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
    # Table rows Postgres read to answer the counted statements (audit 2026-12-09). Returned rows alone miss a
    # query that aggregates the whole library into one row. Counted only by a `CountingConnection(..., scan_rows=True)`.
    scanned_rows: int = 0
    # Statements that read a relation but could not be re-run to measure it; a scanned_rows contract allows none.
    unmeasured_reads: int = 0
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
    # Rows Postgres itself read from the inventory tables (its table statistics): set-based work such as an
    # insert ... select build reads every album inside the server while returning and counting almost nothing.
    inventory_rows_read: int = 0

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


# Statements EXPLAIN ANALYZE can run: reads and writes, after leading comments and parentheses.
_MEASURABLE_STATEMENT = re.compile(r"^[\s(]*(?:select|with|values|table|insert|update|delete|merge)\b", re.IGNORECASE)
# Effects a savepoint rollback does not undo: a statement calling these is not re-run. nextval is re-run:
# a rolled-back call only leaves a gap in the test database's sequence, which no order or uniqueness depends on.
_NOT_REPEATABLE = re.compile(
    r"\b(?:setval|pg_advisory_lock|pg_advisory_lock_shared|pg_advisory_unlock\w*|pg_try_advisory_lock"
    r"|pg_try_advisory_lock_shared|pg_sleep\w*|dblink\w*|lo_\w+)\s*\(",
    re.IGNORECASE,
)
_READS_RELATION = re.compile(r"\b(?:from|join)\b", re.IGNORECASE)
_COMMENTS_AND_LITERALS = re.compile(r"--[^\n]*|/\*.*?\*/|'(?:[^']|'')*'|\$(\w*)\$.*?\$\1\$", re.DOTALL)
# Rows the transaction's own heap and index scans read, functions and triggers included: exact integers, live.
# Per table, so a statement whose functions read more than its plan shows names the tables (largest_reads).
_XACT_ROWS_READ = (
    "select schemaname || '.' || relname, seq_tup_read + coalesce(idx_tup_fetch, 0)"
    " from pg_catalog.pg_stat_xact_user_tables"
)
# A table's current size in pages, by its schema and name.
_TABLE_PAGES = (
    "select pg_catalog.pg_relation_size(format('%%I.%%I', %s::text, %s::text)::regclass)"
    " / current_setting('block_size')::bigint"
)


def scanned_rows_treatment(text: str | None) -> str:
    """How a statement counts toward scanned_rows: "measure" it, an "unmeasured" read, or "skip" (reads nothing).

    Comments and literals are blanked first, so neither can hide or fake a keyword.
    """
    if text is None:
        return "unmeasured"
    code = _COMMENTS_AND_LITERALS.sub(" ", text)
    if _MEASURABLE_STATEMENT.match(code) and not _NOT_REPEATABLE.search(code):
        return "measure"
    return "unmeasured" if _READS_RELATION.search(code) else "skip"


def _query_text(query) -> str | None:
    if isinstance(query, str):
        return query
    if isinstance(query, bytes):
        return query.decode("utf-8", "replace")
    as_string = getattr(query, "as_string", None)
    if as_string is None:
        return None
    try:
        return as_string(None)
    except Exception:  # noqa: BLE001 - a composed query that needs a live context: measured as unknown
        return None


def scanned_table_rows(plan: Mapping[str, object]) -> int:
    """Rows every relation scan of an EXPLAIN ANALYZE plan read: rows it produced plus rows it filtered out."""
    own = 0
    if plan.get("Relation Name"):
        loops = float(plan.get("Actual Loops", 1) or 0)
        read = sum(float(plan.get(key, 0) or 0) for key in ("Actual Rows", "Rows Removed by Filter", "Rows Removed by Index Recheck"))
        own = round(read * loops)
    return own + sum(scanned_table_rows(child) for child in plan.get("Plans", ()))


def _count_scanned_rows(connection, counts: OperationCounts, query, params) -> None:
    """Runs a statement once more under EXPLAIN ANALYZE in a savepoint it rolls back, and adds the rows it read.

    The plan sees every relation scan, index-only scans included; the transaction's table statistics also see
    rows read inside functions and triggers, which a plan hides. The larger of the two is counted. A statement
    that reads a relation but cannot be re-run counts as an unmeasured read instead.
    """
    text = _query_text(query)
    treatment = scanned_rows_treatment(text)
    if treatment != "measure":
        counts.unmeasured_reads += treatment == "unmeasured"
        return
    from psycopg import sql
    from psycopg.rows import tuple_row

    explained_statement = sql.SQL(text) if isinstance(query, (str, bytes)) else query
    explained = sql.SQL("EXPLAIN (ANALYZE, FORMAT JSON) ") + explained_statement
    # The app's connections answer dict rows; these are read by position.
    with connection.transaction(force_rollback=True), connection.cursor(row_factory=tuple_row) as cursor:
        cursor.execute(_XACT_ROWS_READ)
        before = dict(cursor.fetchall())
        cursor.execute(*_statement(explained, params))
        document = cursor.fetchone()[0]
        cursor.execute(_XACT_ROWS_READ)
        read_by_table = {table: int(read) - int(before.get(table, 0)) for table, read in cursor.fetchall()}
        read_by_table = {table: read for table, read in read_by_table.items() if read}
        read_in_transaction = sum(read_by_table.values())
        # The statement planned again with sequential scans off: a table it still reads whole has no index that
        # serves the read. Recorded with its size for read_by_key; the setting ends with the rolled-back savepoint.
        cursor.execute("set local enable_seqscan = off")
        cursor.execute(*_statement(sql.SQL("EXPLAIN (VERBOSE, FORMAT JSON) ") + explained_statement, params))
        forced = cursor.fetchone()[0]
        for schema, table in _sequentially_scanned((json.loads(forced) if isinstance(forced, str) else forced)[0]["Plan"]):
            cursor.execute(_TABLE_PAGES, (schema, table))
            counts.__dict__.setdefault("sequential_scans", []).append((f"{schema}.{table}", cursor.fetchone()[0]))
    plan = (json.loads(document) if isinstance(document, str) else document)[0]["Plan"]
    rows = max(scanned_table_rows(plan), int(read_in_transaction))
    counts.scanned_rows += rows
    # Each statement's share, so a count that differs between runs or machines names the statement (largest_reads).
    counts.__dict__.setdefault("scanned_by_statement", []).append((rows, _statement_label(text, plan)))
    tables = counts.__dict__.setdefault("scanned_by_table", {})
    for table, read in read_by_table.items():
        tables[table] = tables.get(table, 0) + read
    # Its plan too, with the planner's estimates: a count that changes between runs shows which choice changed.
    counts.__dict__.setdefault("plan_by_statement", []).append((rows, _plan_outline(plan)))


def _sequentially_scanned(plan: Mapping[str, object]) -> list[tuple[str, str]]:
    """The (schema, table) of every table a verbose plan reads with a sequential scan."""
    own = [(plan["Schema"], plan["Relation Name"])] if plan.get("Node Type") == "Seq Scan" else []
    return own + [table for child in plan.get("Plans", ()) for table in _sequentially_scanned(child)]


def _statement_label(text: str | None, plan: Mapping[str, object]) -> str:
    """The statement's opening words and each relation scan its plan made, with the rows that scan read."""
    scans: list[str] = []

    def walk(node: Mapping[str, object]) -> None:
        if node.get("Relation Name"):
            read = sum(float(node.get(key, 0) or 0) for key in ("Actual Rows", "Rows Removed by Filter", "Rows Removed by Index Recheck"))
            scans.append(f"{node.get('Node Type')}:{node['Relation Name']}={round(read * float(node.get('Actual Loops', 1) or 0))}")
        for child in node.get("Plans", ()):
            walk(child)

    walk(plan)
    return f"{' '.join(str(text or '').split())[:90]} [{', '.join(scans)}]"


def _plan_outline(node: Mapping[str, object], depth: int = 0) -> str:
    """One line per plan node: its type, relation and index, estimated against actual rows (times loops), cost."""
    name = " ".join(str(part) for part in (
        node.get("Node Type"), node.get("Relation Name") and f"on {node['Relation Name']}",
        node.get("Index Name") and f"using {node['Index Name']}") if part)
    line = (f"{'  ' * depth}{name} (est {node.get('Plan Rows')}, actual {node.get('Actual Rows')}"
            f" x{node.get('Actual Loops')}, removed {node.get('Rows Removed by Filter', 0)},"
            f" cost {node.get('Total Cost')})")
    return "\n".join([line, *(_plan_outline(child, depth + 1) for child in node.get("Plans", ()))])


def largest_plan(counts: OperationCounts) -> str:
    """The plan of the statement that read the most rows, for a failed scanned_rows budget."""
    plans = sorted(getattr(counts, "plan_by_statement", ()), key=lambda read: -read[0])
    return plans[0][1] if plans else ""


def largest_reads(counts: OperationCounts, limit: int = 5) -> str:
    """The statements that read the most rows, largest first."""
    reads = sorted(getattr(counts, "scanned_by_statement", ()), key=lambda read: -read[0])[:limit]
    tables = sorted(getattr(counts, "scanned_by_table", {}).items(), key=lambda read: (-read[1], read[0]))
    by_table = ", ".join(f"{table}={rows}" for table, rows in tables)
    return "; ".join(f"{rows} rows: {label}" for rows, label in reads) + (f"; by table: {by_table}" if by_table else "")


class CountingCursor:
    def __init__(self, cursor, counts: OperationCounts, scan_connection=None):
        self._cursor = cursor
        self._counts = counts
        self._scan_connection = scan_connection

    def execute(self, query, params=None, *args, **kwargs):
        self._counts.sql_statements += 1
        if self._scan_connection is not None:
            _count_scanned_rows(self._scan_connection, self._counts, query, params)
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

    def __init__(self, connection, counts: OperationCounts, *, scan_rows: bool = False):
        """`scan_rows` (a real psycopg connection only) also counts the table rows each read made Postgres read."""
        self._connection = connection
        self._counts = counts
        self._scan_connection = connection if scan_rows else None

    def cursor(self, *args, **kwargs):
        return CountingCursor(self._connection.cursor(*args, **kwargs), self._counts, self._scan_connection)

    def execute(self, query, params=None, *args, **kwargs):
        self._counts.sql_statements += 1
        if self._scan_connection is not None:
            _count_scanned_rows(self._scan_connection, self._counts, query, params)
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
                + (f"; largest reads: {largest_reads(counts)}\nlargest plan:\n{largest_plan(counts)}"
                   if metric == "scanned_rows" else "")
            )
    return violations


def read_by_key(interaction_id: str, size: int, counts: OperationCounts) -> list[str]:
    """Planned again with sequential scans off, no counted statement still reads a table of more than one page
    whole: every such read can go through an index. For a small library, where the planner rightly reads a
    few-page table whole and an absolute row count says more about the plan than about the code.

    Only the counted statement itself is planned again. A statement it runs inside a function is not, so the
    function's reads stay covered only by the large cardinality's scanned_rows budget."""
    return [
        f"{interaction_id}: with sequential scans off, a read of {table} ({pages} pages) at cardinality {size} "
        f"still scans the table; a small library's reads go by key or read a table of at most one page"
        for table, pages in sorted(set(getattr(counts, "sequential_scans", ()))) if pages > 1
    ]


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
    small_reads_by_key: bool = False,
) -> tuple[OperationCounts, OperationCounts]:
    """Runs one interaction at two cardinalities; enforces budgets and growth.

    `small_reads_by_key` checks the small cardinality with `read_by_key` instead of its scanned_rows budget; the
    large cardinality's budgets and the growth bound still apply."""
    if not (0 < small < large):
        raise ValueError(f"{interaction_id}: scale pair needs 0 < small < large")
    actual = {"small": small, "large": large, "budgets": dict(budgets), "growth": None if growth is None else tuple(growth)}
    mismatches = [*_registry_mismatches(interaction_id, actual, registry), *_problematic_index_mismatches(interaction_id)]
    if mismatches:
        raise AssertionError("\n".join(mismatches))
    small_counts = run(small)
    large_counts = run(large)
    violations = [
        f"{interaction_id}: {counts.unmeasured_reads} read(s) at {size} could not be measured for scanned_rows"
        for size, counts in ((small, small_counts), (large, large_counts))
        if "scanned_rows" in budgets and counts.unmeasured_reads
    ] + [
        *(read_by_key(interaction_id, small, small_counts) if small_reads_by_key else ()),
        *_check_budgets(interaction_id, "small", small, small_counts,
                        {metric: budget for metric, budget in budgets.items()
                         if not (small_reads_by_key and metric == "scanned_rows")}),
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
    operations = dict.fromkeys([*budgets, *([growth[0]] if growth is not None else [])])
    _record_measured_id(interaction_id, {
        str(size): {operation: getattr(counts, operation) for operation in operations}
        for size, counts in ((small, small_counts), (large, large_counts))
    }, focused=registry is not None, unjudged_small=["scanned_rows"] if small_reads_by_key else [])
    return small_counts, large_counts


def measure_in_process_proof(**kwargs) -> tuple[OperationCounts, OperationCounts]:
    """A proof of an entry whose registered contract is another test, such as a proof on doubles of a route that
    BI-20 proves on a real database. It enforces its own budgets and growth and never proves the entry."""
    growth = kwargs.get("growth")
    registry = {"interactions": [{
        "id": kwargs["interaction_id"],
        "cardinalities": {"small": kwargs["small"], "production": kwargs["large"]},
        "budgets": dict(kwargs["budgets"]),
        "growth": None if growth is None else {"metric": growth[0], "largeMinusSmallMax": growth[1]},
    }]}
    return measure_scale_pair(registry=registry, **kwargs)


def _record_measured_id(interaction_id: str, counts: Mapping[str, Mapping[str, float]], *, focused: bool,
                        unjudged_small: list[str]) -> None:
    """Under the gate runner, records which test measured which id so the runner
    can prove each contract entry's own test measured it, and what it measured:
    {"<cardinality>": {"<operation>": count}} for the budgeted operations.
    A measurement against a registry of its own is marked "focused": its counts can be read from a passing run,
    and the runner never takes the line as an entry's proof. "unjudgedSmall" names the operations whose budget
    did not judge the small cardinality, so a report of the limits leaves those counts out."""
    evidence = os.environ.get(EVIDENCE_ENV)
    if not evidence:
        return
    # "tests/py/test_x.py::test_name[param] (call)" -> "test_name"
    current = os.environ.get("PYTEST_CURRENT_TEST", "")
    test = current.rsplit(" ", 1)[0].split("::")[-1].split("[", 1)[0] or None
    with open(evidence, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"id": interaction_id, "test": test, "counts": counts, **({"focused": True} if focused else {}),
                                 **({"unjudgedSmall": unjudged_small} if unjudged_small else {})}) + "\n")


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
