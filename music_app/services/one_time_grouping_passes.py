"""The state of the one-time grouping passes (0464, library.one_time_grouping_passes), and the runner that does
them once per library, in order: regroup, carry, copy labels, bonus joins (0484).

A pass records the rules version it runs under, its resume point (the last id of its last committed batch), its
counts and its completion marker. A row of an older version starts the pass again from the beginning; a row of
this version resumes; a ready row of this version is done. Each pass moves its row in the commit of its batch.

The runner (``GroupingPasses``) starts with the app: in worker mode it queues one keyed job, otherwise it runs on a
thread of its own. A library whose passes are all ready at this version costs one read and queues nothing. It is on
unless ``ENABLED_KEY`` is 0, and stops between batches; a stopped run resumes at the next start. A request or a
library scan also ends a pass between batches, and it resumes once they have ended: a pass asks with its batch's
publication locks taken, so it gives them back instead of waiting with them. Its progress is
on the job row (worker mode) or in ``progress`` (shown on /status).
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import logging
import os
import threading
from typing import Any

from music_app.services import foreground_requests

_LOGGER = logging.getLogger(__name__)

JOB_KIND = "library.grouping-passes"
# On unless set to 0 (an operator holding the passes back; the Python tests run them directly).
ENABLED_KEY = "ALBUM_HAVEN_GROUPING_PASSES_ENABLED"
PASSES = ("regroup", "carry", "copy_labels", "bonus_joins")

_STATE_SQL = """
    select * from library.one_time_grouping_passes where library_id = %(library_id)s and pass = %(pass)s for update
"""
# A new pass, or one of an older version started again from the beginning; a pass of this version resumes.
_START_SQL = """
    insert into library.one_time_grouping_passes as passes (library_id, pass, version, status, total)
    values (%(library_id)s, %(pass)s, %(version)s, 'building', %(total)s)
    on conflict (library_id, pass) do update
      set version = excluded.version, status = 'building', resume_after = 0, done = 0, changed = 0,
          total = excluded.total, updated_at = now()
      where passes.version <> excluded.version
    returning *
"""
# A batch may add rows a later batch reads (a split's parts): the total grows with them.
_ADVANCE_SQL = """
    update library.one_time_grouping_passes
    set resume_after = %(resume_after)s, done = done + %(done)s, changed = changed + %(changed)s,
        total = greatest(total, done + %(done)s), updated_at = now()
    where library_id = %(library_id)s and pass = %(pass)s
    returning *
"""
_READY_SQL = """
    update library.one_time_grouping_passes set status = 'ready', updated_at = now()
    where library_id = %(library_id)s and pass = %(pass)s
"""
_READY_PASSES_SQL = """
    select pass, version from library.one_time_grouping_passes
    where library_id = %(library_id)s and status = 'ready'
"""
_LIBRARY_SQL = """
    select libraries.id as library_id from app.bootstrap_owners owners
    join library.libraries libraries on libraries.owner_account_id = owners.account_id
    where owners.owner_key = 'local-bootstrap-owner' and libraries.name = 'Local Library'
      and libraries.library_kind = 'local'
    limit 1
"""


def state(connection: Any, library_id: int, pass_name: str, version: int,
          total: Callable[[], int]) -> Mapping[str, object]:
    """The pass's row, locked: this version's (resumed), or a fresh one with ``total()`` items."""
    keys = {"library_id": int(library_id), "pass": pass_name}
    row = connection.execute(_STATE_SQL, keys).fetchone()
    if row is None or int(row["version"]) != int(version):
        row = connection.execute(_START_SQL, {**keys, "version": int(version), "total": int(total())}).fetchone()
    return row


def advance(connection: Any, library_id: int, pass_name: str, *, resume_after: int, done: int,
            changed: int = 0) -> Mapping[str, object]:
    return connection.execute(_ADVANCE_SQL, {"library_id": int(library_id), "pass": pass_name,
                                             "resume_after": int(resume_after), "done": int(done),
                                             "changed": int(changed)}).fetchone()


def mark_ready(connection: Any, library_id: int, pass_name: str) -> None:
    connection.execute(_READY_SQL, {"library_id": int(library_id), "pass": pass_name})


def _versions() -> dict[str, int]:
    from music_app.services import (
        album_bonus_join_queue_pass, album_copy_label_pass, album_part_carry_over, album_regroup_backfill)

    return {"regroup": album_regroup_backfill.VERSION, "carry": album_part_carry_over.PASS_VERSION,
            "copy_labels": album_copy_label_pass.VERSION, "bonus_joins": album_bonus_join_queue_pass.VERSION}


def pending_passes(connection: Any) -> list[str]:
    """The passes the active library has not finished at their current version, in order; one keyed read."""
    library = connection.execute(_LIBRARY_SQL).fetchone()
    if library is None:
        return []
    ready = {(str(row["pass"]), int(row["version"])) for row in connection.execute(
        _READY_PASSES_SQL, {"library_id": int(library["library_id"])}).fetchall()}
    versions = _versions()
    return [name for name in PASSES if (name, versions[name]) not in ready]


def run_passes(config: Mapping[str, object], connection: Any, *, report: Callable[[str], None],
               stopped: Callable[[], bool] = lambda: False,
               finished: Callable[[str, float, Mapping[str, object]], None] = lambda *_pass: None) -> bool:
    """Every pending pass, in order, on this connection; True when all are ready. Each pass commits per batch
    and checks ``stopped`` between batches. ``finished`` gets each pass that became ready in this run: its name,
    the seconds it took and its result."""
    from time import perf_counter

    from music_app.services import (
        album_bonus_join_queue_pass, album_copy_label_pass, album_part_carry_over, album_regroup_backfill)

    runners = {"regroup": album_regroup_backfill.apply, "carry": album_part_carry_over.carry_pass,
               "copy_labels": album_copy_label_pass.apply, "bonus_joins": album_bonus_join_queue_pass.apply}
    for name in pending_passes(connection):
        connection.commit()
        started = perf_counter()
        result = runners[name](connection, config, report=report, stopped=stopped)
        if not result.get("ready"):
            return False
        finished(name, perf_counter() - started, result)
    connection.commit()
    return True


_PROGRESS: dict[str, str] = {}
_PROGRESS_LOCK = threading.Lock()


def progress(config: Mapping[str, object]) -> str | None:
    """The running passes' last progress line, for /status; None when none runs. In worker mode it is the live
    job's (one read of the live-kind index): a queued job reads as starting."""
    from music_app.worker import job_store, web_runs_background

    if not web_runs_background(config):
        job = job_store(config).live_job(JOB_KIND)
        return None if job is None else str((job.get("progress") or {}).get("line") or "Starting")
    with _PROGRESS_LOCK:
        return _PROGRESS.get(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""))


def _enabled(config: Mapping[str, object]) -> bool:
    return str(config.get(ENABLED_KEY, os.environ.get(ENABLED_KEY, "1"))).strip().casefold() not in {"0", "false", "no"}


class GroupingPasses:
    """Starts the passes with the app, once per library (see the module)."""

    def __init__(self, config: Mapping[str, object], *, logger: logging.Logger | None = None, connect=None,
                 scan_running: Callable[[], bool] = lambda: False):
        self._config = config
        self._logger = logger or _LOGGER
        self._connect = connect
        self._scan_running = scan_running
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _connection(self):
        from music_app.services.postgres_connections import MAINTENANCE_WORKLOAD, leased_connection

        database_url = str(self._config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")
        if self._connect is not None:
            return self._connect(database_url)
        # One connection for the run, from the maintenance pool, which is sized for it: every batch commits on it and
        # takes only transaction locks, so it holds nothing while the run waits.
        return leased_connection(database_url, workload=MAINTENANCE_WORKLOAD)

    def start(self, *, after_seconds: float = 0) -> None:
        """Checks for pending passes and runs (or queues) them on a thread of its own, so the caller, an app
        start, reads nothing; the thread begins ``after_seconds`` from now, between requests and while no scan runs."""
        if (not _enabled(self._config) or self._thread is not None
                or not str(self._config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()):
            return
        self._thread = threading.Thread(target=self._check_and_run, args=(after_seconds,),
                                        name="albumhaven-grouping-passes", daemon=True)
        self._thread.start()

    def _check_and_run(self, after_seconds: float) -> None:
        if self._stop.wait(after_seconds):
            return
        foreground_requests.wait_for_requests_and_scan(self._stop, self._scan_running)
        if self._stop.is_set():
            return
        try:
            with self._connection() as connection:
                pending = pending_passes(connection)
        except Exception:
            self._logger.warning("The grouping passes could not be checked; they are checked at the next start.",
                                 exc_info=True)
            return
        if not pending:
            return
        from music_app.worker import enqueue, web_runs_background

        if not web_runs_background(self._config):
            try:
                enqueue(self._config, JOB_KIND, dedupe_key="local")
            except Exception:
                self._logger.warning("The grouping passes could not be queued; they are queued at the next start.",
                                     exc_info=True)
            return
        self.run()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def run(self, *, stopped: Callable[[], bool] | None = None,
            report: Callable[[str], None] | None = None,
            finished: Callable[[str, float, Mapping[str, object]], None] | None = None) -> bool:
        identity = str(self._config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")
        batch_owed = made_way = False

        def ended() -> bool:
            return self._stop.is_set() or (stopped is not None and stopped())

        def stop_requested() -> bool:
            # Each pass asks once per batch, its locks taken. One batch after each wait runs whatever requests are in
            # flight, so steady traffic never holds the passes for good.
            nonlocal batch_owed, made_way
            if ended():
                return True
            made_way = self._scan_running() or (foreground_requests.busy() and not batch_owed)
            batch_owed = False
            return made_way

        with _PROGRESS_LOCK:
            _PROGRESS[identity] = "Starting"

        def reported(line: str) -> None:
            with _PROGRESS_LOCK:
                _PROGRESS[identity] = line
            if report is not None:
                report(line)

        def pass_finished(name: str, seconds: float, result: Mapping[str, object]) -> None:
            # The one record of what a pass cost this library.
            self._logger.info("Grouping pass %s finished in %.1f s: %s", name, seconds,
                              {key: value for key, value in result.items() if key != "ready"})
            if finished is not None:
                finished(name, seconds, result)

        try:
            with self._connection() as connection:
                while not ended():
                    batch_owed, made_way = True, False
                    ready = run_passes(self._config, connection, report=reported, stopped=stop_requested,
                                       finished=pass_finished)
                    if ready or not made_way:
                        return ready
                    # The pass rolled its transaction back, and its locks with it, before it returned.
                    foreground_requests.wait_for_requests_and_scan(self._stop, self._scan_running)
            return False
        except Exception:
            self._logger.warning("The grouping passes failed; they resume at the next start.", exc_info=True)
            return False
        finally:
            with _PROGRESS_LOCK:
                _PROGRESS.pop(identity, None)


def run_job(context: Any) -> None:
    """The worker's passes (worker mode), their progress line on the job row, stopped with the runner."""
    from music_app.worker.runner import JobStopped

    GroupingPasses(context.config, logger=context.logger).run(
        stopped=context.stop_requested, report=lambda line: context.progress(line=line))
    if context.stop_requested():
        raise JobStopped()
