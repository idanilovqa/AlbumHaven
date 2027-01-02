"""Persistent, path-free health reporting for library filesystem watchers."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from hashlib import sha256
from threading import Lock
from typing import Any
from uuid import uuid4

from music_app.services.library_watch import LibraryEvent, LibraryEventKind
from music_app.services.postgres_connections import leased_connection as _leased_connection


WATCH_HEALTH_MESSAGE = "Some library changes may have been missed."
_APP_DATABASE_URL_KEY = "ALBUM_HAVEN_APP_DATABASE_URL"
_HEALTH_EVENT_KINDS = {
    LibraryEventKind.OVERFLOW,
    LibraryEventKind.ROOT_UNAVAILABLE,
}
_HEALTH_PROBLEM_STATES = {
    "overflow",
    "root_unavailable",
    "reconciliation_failed",
    "stable_write_unavailable",
}

_BOOTSTRAP_LIBRARY_SQL = """
with bootstrap_library as (
  select library.libraries.id
  from app.bootstrap_owners
  join library.libraries
    on library.libraries.owner_account_id = app.bootstrap_owners.account_id
   and library.libraries.name = 'Local Library'
   and library.libraries.library_kind = 'local'
  where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
  limit 1
)
"""

_UPSERT_LIBRARY_WATCH_HEALTH_SQL = _BOOTSTRAP_LIBRARY_SQL + """
/* watch_health_upsert */
update library.libraries
set metadata = jsonb_set(
      coalesce(library.libraries.metadata, '{}'::jsonb),
      '{library_watch_health}',
      coalesce(library.libraries.metadata -> 'library_watch_health', '{}'::jsonb)
        || jsonb_build_object(
             %(root_id)s::text,
             jsonb_build_object(
               'state', %(state)s::text,
               'detected_at', %(detected_at_text)s::text,
               'event_id', %(event_id)s::text,
               'observed_at', %(observed_at_text)s::text
             )
           ),
      true
    ),
    updated_at = now()
from bootstrap_library
where library.libraries.id = bootstrap_library.id
  and (
    nullif(
      library.libraries.metadata
        #>> array['library_watch_health', %(root_id)s::text, 'detected_at'],
      ''
    ) is null
    or coalesce(
      nullif(library.libraries.metadata
        #>> array['library_watch_health', %(root_id)s::text, 'observed_at'], ''),
      library.libraries.metadata
        #>> array['library_watch_health', %(root_id)s::text, 'detected_at']
    )::timestamptz <= %(observed_at)s::timestamptz
  );
"""

_LOAD_LIBRARY_WATCH_HEALTH_SQL = _BOOTSTRAP_LIBRARY_SQL + """
/* watch_health_load */
select coalesce(
         library.libraries.metadata -> 'library_watch_health',
         '{}'::jsonb
       ) as library_watch_health
from library.libraries
join bootstrap_library on bootstrap_library.id = library.libraries.id;
"""


# A health warning's upsert or clear waits for this lock. A new row that only names the library (a cover reference, a
# playback claim) does not: `for update` made every such request wait until the whole publication committed.
_LOCK_LIBRARY_WATCH_HEALTH_SQL = (
    _LOAD_LIBRARY_WATCH_HEALTH_SQL.rstrip().rstrip(";") + " for no key update of libraries;"
)


class LibraryRootUnhealthyError(RuntimeError):
    """A destructive publication cannot establish healthy affected roots."""


# Scans that walk every root and re-read every changed or outdated file, so
# their observed roots are known current: a manual full rescan, and a forced
# scan such as the startup metadata repair.
FORCED_FULL_SCAN_MODE = "forced_full_scan"
_ROOT_CLEARING_SCAN_MODES = frozenset({"manual_full_rescan", FORCED_FULL_SCAN_MODE})


@contextmanager
def guard_destructive_library_publication(connection, root_ids):
    # Use the publisher's transaction and a fresh statement after its advisory
    # lock. Health upserts/clears update this same row, serializing the decision
    # with other processes until inventory publication commits.
    row = connection.execute(
        _LOCK_LIBRARY_WATCH_HEALTH_SQL
    ).fetchone()
    payload = _row_value(row, "library_watch_health")
    if not isinstance(payload, Mapping) or any(str(root_id) in payload for root_id in root_ids):
        raise LibraryRootUnhealthyError(WATCH_HEALTH_MESSAGE)
    yield


@contextmanager
def guard_recovery_library_publication(
    connection,
    root_ids,
    *,
    detected_before: str,
):
    """Allow recovery over known warnings while rejecting newer failures."""

    row = connection.execute(
        _LOCK_LIBRARY_WATCH_HEALTH_SQL
    ).fetchone()
    payload = _row_value(row, "library_watch_health")
    if not isinstance(payload, Mapping):
        raise LibraryRootUnhealthyError(WATCH_HEALTH_MESSAGE)
    for root_id in root_ids:
        problem = payload.get(str(root_id))
        if not isinstance(problem, Mapping):
            continue
        # A repeat keeps the warning's identity (detected_at) but records when it was last seen.
        detected_at = str(problem.get("observed_at") or problem.get("detected_at") or "")
        try:
            normalized_detected_at = _normalized_cutoff(
                detected_at,
                fallback=lambda: datetime.max.replace(tzinfo=timezone.utc),
            )
        except (TypeError, ValueError):
            raise LibraryRootUnhealthyError(WATCH_HEALTH_MESSAGE) from None
        if not detected_at or (
            normalized_detected_at > detected_before
            and not _catch_up_may_publish_over(problem.get("state"))
        ):
            raise LibraryRootUnhealthyError(WATCH_HEALTH_MESSAGE)
    yield


def _catch_up_may_publish_over(state: object) -> bool:
    """A newer overflow keeps the root flagged but must not discard a catch-up.

    The catch-up read every file itself, so its result is never older than the
    published one; the newer overflow survives clearing and schedules another
    catch-up. A root that became unavailable could make files look deleted,
    so every other newer problem still refuses publication.
    """
    return str(state or "") == "overflow"

_CLEAR_LIBRARY_WATCH_HEALTH_SQL = _BOOTSTRAP_LIBRARY_SQL + """
/* watch_health_clear */
update library.libraries
set metadata = jsonb_set(
      coalesce(library.libraries.metadata, '{}'::jsonb),
      '{library_watch_health}',
      coalesce(
        (
          select jsonb_object_agg(health_entry.key, health_entry.value)
          from jsonb_each(
            coalesce(
              library.libraries.metadata -> 'library_watch_health',
              '{}'::jsonb
            )
          ) as health_entry
          where not (
            health_entry.key = any(%(root_ids)s::text[])
            and nullif(health_entry.value ->> 'detected_at', '') is not null
            and coalesce(nullif(health_entry.value ->> 'observed_at', ''), health_entry.value ->> 'detected_at')::timestamptz
              <= %(detected_before)s::timestamptz
          )
        ),
        '{}'::jsonb
      ),
      true
    ),
    updated_at = now()
from bootstrap_library
where library.libraries.id = bootstrap_library.id;
"""


def opaque_root_key(root_id: object) -> str:
    normalized = str(root_id or "").strip()
    return f"root_{sha256(normalized.encode('utf-8')).hexdigest()[:16]}"


@dataclass(frozen=True, slots=True)
class LibraryWatchHealthProblem:
    root_id: str
    state: str
    detected_at: str
    event_id: str = ""
    # The latest time the problem was seen. Recovery cut-offs read it; the identity (detected_at, event_id), which
    # an account's dismissal is keyed by, stays from the first time while the same problem continues.
    observed_at: str = ""

    @property
    def last_observed(self) -> str:
        return self.observed_at or self.detected_at

    @property
    def message(self) -> str:
        return WATCH_HEALTH_MESSAGE

    def as_public_dict(self) -> dict[str, str]:
        return {
            "state": self.state,
            "root_key": opaque_root_key(self.root_id),
            "detected_at": self.detected_at,
            "message": WATCH_HEALTH_MESSAGE,
            **({"event_id": self.event_id} if self.event_id else {}),
        }


class PostgresLibraryWatchHealthStore:
    """Store one current watcher-health problem per configured root."""

    def __init__(
        self,
        config: Mapping[str, object],
        *,
        connect: Callable[[str], Any] | None = None,
    ) -> None:
        self._database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip()
        self._connect = connect or _connect

    def upsert(self, problem: LibraryWatchHealthProblem) -> None:
        with self._connect_to_database() as connection:
            connection.execute(
                _UPSERT_LIBRARY_WATCH_HEALTH_SQL,
                {
                    "root_id": problem.root_id,
                    "state": problem.state,
                    "detected_at_text": problem.detected_at,
                    "event_id": problem.event_id,
                    "observed_at": problem.last_observed,
                    "observed_at_text": problem.last_observed,
                },
            )
            _commit_if_supported(connection)

    def load(self) -> list[LibraryWatchHealthProblem]:
        with self._connect_to_database() as connection:
            row = connection.execute(_LOAD_LIBRARY_WATCH_HEALTH_SQL).fetchone()
        payload = _row_value(row, "library_watch_health")
        if not isinstance(payload, Mapping):
            return []
        problems: list[LibraryWatchHealthProblem] = []
        for root_id, value in payload.items():
            if not isinstance(value, Mapping):
                continue
            normalized_root_id = str(root_id or "").strip()
            state = str(value.get("state") or "").strip()
            detected_at = str(value.get("detected_at") or "").strip()
            if normalized_root_id and state and detected_at:
                problems.append(
                    LibraryWatchHealthProblem(
                        root_id=normalized_root_id,
                        state=state,
                        detected_at=detected_at,
                        event_id=str(value.get("event_id") or "").strip(),
                        observed_at=str(value.get("observed_at") or "").strip(),
                    )
                )
        return sorted(problems, key=lambda problem: problem.root_id)

    def clear(
        self,
        root_ids: Iterable[object],
        *,
        detected_before: str,
    ) -> int:
        normalized = list(
            dict.fromkeys(
                root_id
                for value in root_ids
                if (root_id := str(value or "").strip())
            )
        )
        if not normalized:
            return 0
        existing = {
            problem.root_id
            for problem in self.load()
            if problem.last_observed <= detected_before
        }
        with self._connect_to_database() as connection:
            connection.execute(
                _CLEAR_LIBRARY_WATCH_HEALTH_SQL,
                {
                    "root_ids": normalized,
                    "detected_before": detected_before,
                },
            )
            _commit_if_supported(connection)
        return len(existing.intersection(normalized))

    def _connect_to_database(self) -> Any:
        if not self._database_url:
            raise RuntimeError(
                "ALBUM_HAVEN_APP_DATABASE_URL is required for library watcher health."
            )
        return self._connect(self._database_url)


class LibraryWatchHealthService:
    def __init__(
        self,
        store: PostgresLibraryWatchHealthStore,
        *,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._store = store
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._pending: dict[str, LibraryWatchHealthProblem] = {}
        # Lock order, outermost first, and never taken the other way round:
        #   _persistence_lock: one store write or clear at a time (_record's upsert, _clear_recovered).
        #   _lock: every health decision. The publication guards hold it for their whole publication, so a
        #     warning recorded meanwhile lands after its commit. A clear removes only warnings observed before
        #     its recovery started (store and memory alike), so it never removes one recorded during it.
        #   _pending_view_lock: only while `_pending` itself changes (always under _lock) or is copied by
        #     load_problems. Nothing else is taken or done while it is held.
        # /status reads health through load_problems, which takes only the last: it never waits for a
        # publication (FTC-LIBROOTS-027: 5-16 s behind a whole-root catch-up).
        self._lock = Lock()
        self._persistence_lock = Lock()
        self._pending_view_lock = Lock()
        self._recovered_before: dict[str, str] = {}
        self._recovery_generation: dict[str, int] = {}

    def record_event(self, event: LibraryEvent) -> bool:
        if event.kind not in _HEALTH_EVENT_KINDS:
            return False
        return self._record(event.root_id, event.kind.value)

    def record_problem(self, problem: object) -> bool:
        """Persist a coordinator failure that means watcher events may be missing."""

        state = str(getattr(problem, "code", "") or "").strip()
        if state not in _HEALTH_PROBLEM_STATES:
            return False
        return self._record(
            getattr(problem, "root_id", None),
            state,
        )

    def _record(self, raw_root_id: object, state: str) -> bool:
        root_id = str(raw_root_id or "").strip()
        if not root_id:
            return False
        with self._lock:
            recovery_generation = self._recovery_generation.get(root_id, 0)
            current = self._pending.get(root_id)
        if current is None:
            try:
                current = next((problem for problem in self._store.load() if problem.root_id == root_id), None)
            except Exception:
                current = None  # A health-store outage records a new warning: it must never drop one.
        observed_at = self._now().astimezone(timezone.utc).isoformat()
        problem = (
            # The same problem, continuing: it keeps its identity, so an account's dismissal of it stays.
            replace(current, observed_at=observed_at) if current is not None and current.state == state
            else LibraryWatchHealthProblem(
                root_id=root_id, state=state, detected_at=observed_at, event_id=str(uuid4()), observed_at=observed_at,
            )
        )
        with self._lock:
            # Wall-clock ticks can repeat. Only a recovery completed during
            # this record operation can make its captured warning obsolete.
            if recovery_generation != self._recovery_generation.get(root_id, 0):
                if problem.last_observed <= self._recovered_before.get(root_id, ""):
                    return True
                if problem.event_id == getattr(current, "event_id", None):
                    # The problem it continued was cleared meanwhile: this is a new warning.
                    problem = replace(problem, detected_at=observed_at, event_id=str(uuid4()))
            pending = self._pending.get(root_id)
            if pending is None or pending.last_observed <= problem.last_observed:
                with self._pending_view_lock:
                    self._pending[root_id] = problem
        # Publish pending health before waiting, so new warnings fail closed
        # while an earlier write or recovery owns the persistence boundary.
        with self._persistence_lock:
            with self._lock:
                if self._pending.get(root_id) is not problem:
                    return True
            self._store.upsert(problem)
            with self._lock:
                if self._pending.get(root_id) is problem:
                    with self._pending_view_lock:
                        self._pending.pop(root_id, None)
        return True

    def load_problems(self) -> list[LibraryWatchHealthProblem]:
        # Pending first: a writer upserts a warning before it pops it, so one persisted between the two reads
        # is in the stored ones. A pending warning still wins over its stored older self.
        with self._pending_view_lock:
            pending = dict(self._pending)
        problems = {problem.root_id: problem for problem in self._store.load()}
        problems.update(pending)
        return sorted(problems.values(), key=lambda problem: problem.root_id)

    def root_allows_destructive_reconciliation(self, root_id: object) -> bool:
        normalized = str(root_id or "").strip()
        with self._lock:
            if normalized in self._pending:
                return False
        try:
            return all(
                problem.root_id != normalized for problem in self._store.load()
            )
        except Exception:
            # A health-store outage must fail closed for destructive changes.
            return False

    @contextmanager
    def publication_guard(self, connection, root_ids):
        roots = tuple(str(root_id) for root_id in root_ids)
        # Keep failed/not-yet-persisted warnings in the same decision as the
        # database check. New local warnings linearize after this publication.
        with self._lock:
            if any(root_id in self._pending for root_id in roots):
                raise LibraryRootUnhealthyError(WATCH_HEALTH_MESSAGE)
            with guard_destructive_library_publication(connection, roots):
                yield

    def recovery_publication_guard(self, reconciliation_started_at: object):
        detected_before = _normalized_cutoff(
            reconciliation_started_at,
            fallback=self._now,
        )

        @contextmanager
        def guard(connection, root_ids):
            roots = tuple(str(root_id) for root_id in root_ids)
            with self._lock:
                if any(
                    problem.last_observed > detected_before
                    and not _catch_up_may_publish_over(problem.state)
                    for root_id in roots
                    if (problem := self._pending.get(root_id)) is not None
                ):
                    raise LibraryRootUnhealthyError(WATCH_HEALTH_MESSAGE)
                with guard_recovery_library_publication(
                    connection,
                    roots,
                    detected_before=detected_before,
                ):
                    yield

        return guard

    def clear_after_scan(
        self,
        *,
        scan_mode: object,
        observed_root_ids: Iterable[object],
        scan_started_at: object | None = None,
    ) -> int:
        if str(scan_mode or "").strip() not in _ROOT_CLEARING_SCAN_MODES:
            return 0
        return self._clear_recovered(
            observed_root_ids,
            detected_before=_normalized_cutoff(
                scan_started_at,
                fallback=self._now,
            ),
        )

    def clear_after_reconciliation(
        self,
        *,
        observed_root_ids: Iterable[object],
        reconciliation_started_at: object,
    ) -> int:
        """Clear only warnings that predate a successful root catch-up."""

        return self._clear_recovered(
            observed_root_ids,
            detected_before=_normalized_cutoff(
                reconciliation_started_at,
                fallback=self._now,
            ),
        )

    def _clear_recovered(
        self,
        observed_root_ids: Iterable[object],
        *,
        detected_before: str,
    ) -> int:
        normalized = {
            root_id
            for value in observed_root_ids
            if (root_id := str(value or "").strip())
        }
        with self._persistence_lock:
            cleared = self._store.clear(
                normalized,
                detected_before=detected_before,
            )
            with self._lock:
                for root_id in normalized:
                    self._recovery_generation[root_id] = self._recovery_generation.get(root_id, 0) + 1
                    # A caller may have captured an old timestamp before this
                    # recovery but not yet published its pending warning.
                    self._recovered_before[root_id] = max(
                        detected_before, self._recovered_before.get(root_id, ""),
                    )
                    problem = self._pending.get(root_id)
                    if problem is not None and problem.last_observed <= detected_before:
                        with self._pending_view_lock:
                            self._pending.pop(root_id, None)
        return cleared


def _row_value(row: object, key: str) -> object:
    if isinstance(row, Mapping):
        return row.get(key)
    if row is None:
        return None
    try:
        return row[0]  # type: ignore[index]
    except (IndexError, KeyError, TypeError):
        return None


def _commit_if_supported(connection: Any) -> None:
    commit = getattr(connection, "commit", None)
    if callable(commit):
        commit()


def _normalized_cutoff(
    value: object,
    *,
    fallback: Callable[[], datetime],
) -> str:
    if isinstance(value, datetime):
        cutoff = value
    elif isinstance(value, (int, float)):
        cutoff = datetime.fromtimestamp(float(value), timezone.utc)
    elif str(value or "").strip():
        normalized = str(value).strip().replace("Z", "+00:00")
        cutoff = datetime.fromisoformat(normalized)
    else:
        cutoff = fallback()
    if cutoff.tzinfo is None:
        cutoff = cutoff.replace(tzinfo=timezone.utc)
    return cutoff.astimezone(timezone.utc).isoformat()


def _connect(database_url: str) -> Any:
    return _leased_connection(database_url)


__all__ = (
    "LibraryEvent",
    "LibraryEventKind",
    "LibraryWatchHealthProblem",
    "LibraryWatchHealthService",
    "PostgresLibraryWatchHealthStore",
    "WATCH_HEALTH_MESSAGE",
    "opaque_root_key",
)
