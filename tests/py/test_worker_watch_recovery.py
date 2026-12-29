"""The watcher's recovery after a full rescan in worker mode: queued by the scan in one statement, run by the
worker that watches, re-arm first and problems cleared last (music_app/services/library_watch_worker.py)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from music_app.services import library_roots, library_watch_host, library_watch_worker
from music_app.worker.jobs import JobStore
from music_app.worker.runner import JobStopped

ROOTS = [{"id": "main", "path": "/fixture-library/main"}, {"id": "hoard", "path": "/fixture-library/hoard"}]
PAYLOAD = {"scan_mode": "manual_full_rescan", "scan_started_at": 50.0, "observed_root_ids": ["hoard", "main"]}


class Parts:
    """The watching worker's reconciler, watch service and health service, recording the order of their calls."""

    def __init__(self, *, alive_after_re_arm=True, re_arm_error=None):
        self.calls = []
        self.is_alive = False
        self._alive_after_re_arm = alive_after_re_arm
        self._re_arm_error = re_arm_error

    def reconciler_replace_roots(self, roots):
        self.calls.append(("reconciler", tuple(root["id"] for root in roots)))

    def replace_roots(self, roots):
        self.calls.append(("watcher", tuple(root["id"] for root in roots)))
        if self._re_arm_error is not None:
            raise self._re_arm_error
        self.is_alive = self._alive_after_re_arm

    def clear_after_scan(self, **fields):
        self.calls.append(("clear", fields))
        return 1


def _watching(monkeypatch, parts):
    host = SimpleNamespace(
        targeted_reconciler=SimpleNamespace(replace_roots=parts.reconciler_replace_roots),
        runtime=SimpleNamespace(library_watch_service=parts, library_watch_health_service=parts),
    )
    watch = library_watch_worker.WorkerLibraryWatch({})
    watch.host = host
    monkeypatch.setattr(library_watch_worker, "_WATCHING", watch)
    monkeypatch.setattr(library_roots, "get_library_roots", lambda _config: [dict(root) for root in ROOTS])
    return watch


def _context(stopping=False, payload=PAYLOAD):
    return SimpleNamespace(job=SimpleNamespace(payload=payload), stop_requested=lambda: stopping)


def test_the_recovery_re_arms_the_watcher_and_only_then_clears_the_problems(monkeypatch):
    parts = Parts()
    _watching(monkeypatch, parts)

    library_watch_worker.run_recover_job(_context())

    assert parts.calls == [
        ("reconciler", ("main", "hoard")),
        ("watcher", ("main", "hoard")),
        ("clear", {"scan_mode": "manual_full_rescan", "scan_started_at": 50.0, "observed_root_ids": {"main", "hoard"}}),
    ]


@pytest.mark.parametrize("parts", [
    Parts(re_arm_error=OSError("the root cannot be attached")),
    Parts(alive_after_re_arm=False),  # automatic recovery off, or a restart still backing off
], ids=["the re-arm fails", "the watcher is not running after it"])
def test_a_recovery_that_does_not_leave_the_watcher_running_fails_and_clears_no_problem(monkeypatch, parts):
    _watching(monkeypatch, parts)

    with pytest.raises((OSError, RuntimeError)):
        library_watch_worker.run_recover_job(_context())

    assert [name for name, _fields in parts.calls] == ["reconciler", "watcher"], "the problems stay recorded"


def test_a_process_that_does_not_watch_hands_the_job_back_and_never_claims_it(monkeypatch):
    monkeypatch.setattr(library_watch_worker, "_WATCHING", None)

    assert library_watch_worker.watching_here() is False
    with pytest.raises(JobStopped):  # a job claimed just before the watcher lock was lost
        library_watch_worker.run_recover_job(_context())


def test_a_watcher_that_stopped_after_the_claim_hands_the_job_back(monkeypatch):
    parts = Parts()
    _watching(monkeypatch, parts).host = None  # the watcher lock was lost; this object no longer watches

    with pytest.raises(JobStopped):
        library_watch_worker.run_recover_job(_context())

    assert parts.calls == []


def test_a_stopping_worker_hands_the_job_back_before_touching_the_watcher(monkeypatch):
    parts = Parts()
    _watching(monkeypatch, parts)

    with pytest.raises(JobStopped):
        library_watch_worker.run_recover_job(_context(stopping=True))

    assert parts.calls == []


def test_only_the_watching_worker_may_claim_the_recovery():
    from music_app.worker import load_registry

    kind = load_registry().kinds[library_watch_worker.WATCH_RECOVER_JOB_KIND]
    assert kind.lane == "watch" and kind.claimable is library_watch_worker.watching_here
    assert kind.handler is library_watch_worker.run_recover_job


def test_the_scan_end_queues_the_recovery_in_one_statement(monkeypatch):
    statements = []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def execute(self, sql, params=()):
            statements.append((" ".join(str(sql).split()), params))
            return SimpleNamespace(fetchone=lambda: {"id": 7})

        def commit(self):
            return None

    import music_app.worker as worker

    monkeypatch.setattr(worker, "job_store", lambda _config: JobStore(lambda: Connection()))

    library_watch_worker.recover_after_scan(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture"}, scan_mode="manual_full_rescan", scan_started_at=50,
        observed_root_ids={"main", "hoard"})

    [(sql, params)] = statements
    assert sql.startswith("insert into ops.background_jobs") and "on conflict (kind, dedupe_key)" in sql
    assert params[0] == library_watch_worker.WATCH_RECOVER_JOB_KIND and params[1] == "recover"
    assert '"observed_root_ids":["hoard","main"]' in params[2] and '"scan_started_at":50.0' in params[2]


@pytest.mark.parametrize("config", [
    {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture", "SHARED_LIBRARY_BROWSE_ONLY": True},
    {},
], ids=["browse-only install", "no database"])
def test_where_no_watcher_is_configured_the_scan_end_clears_the_problems_itself_and_queues_nothing(monkeypatch, config):
    import music_app.worker as worker
    from music_app.services import library_watch_health

    cleared = []
    monkeypatch.setattr(worker, "enqueue", lambda *_a, **_k: pytest.fail("no worker would ever claim this row"))
    monkeypatch.setattr(library_watch_health, "PostgresLibraryWatchHealthStore", lambda stored: stored)
    monkeypatch.setattr(library_watch_health, "LibraryWatchHealthService", lambda _store: SimpleNamespace(
        clear_after_scan=lambda **fields: cleared.append(fields)))

    assert library_watch_worker.watcher_configured(config) is False
    assert library_watch_worker.build_worker_library_watch(SimpleNamespace(config=config, logger=None)) is None
    library_watch_worker.recover_after_scan(config, scan_mode="manual_full_rescan", scan_started_at=50.0,
                                            observed_root_ids=["main"])

    assert cleared == [{"scan_mode": "manual_full_rescan", "scan_started_at": 50.0, "observed_root_ids": {"main"}}]


def test_a_configured_watcher_with_no_worker_running_still_queues_the_recovery(monkeypatch):
    """The scan end goes by the configuration, never by whether a worker watches right now."""
    import music_app.worker as worker

    queued = []
    monkeypatch.setattr(library_watch_worker, "_WATCHING", None)
    monkeypatch.setattr(worker, "enqueue", lambda _config, kind, **options: queued.append((kind, options["dedupe_key"])))
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture"}

    assert library_watch_worker.watcher_configured(config) is True
    library_watch_worker.recover_after_scan(config, scan_mode="manual_full_rescan", scan_started_at=50.0,
                                            observed_root_ids=["main"])

    assert queued == [(library_watch_worker.WATCH_RECOVER_JOB_KIND, "recover")]


def test_in_process_the_recovery_is_the_same_three_steps_in_the_same_order_and_queues_nothing(monkeypatch):
    parts = Parts()
    monkeypatch.setattr(library_watch_worker, "recover_after_scan",
                        lambda *_a, **_k: pytest.fail("in-process mode queues no recovery job"))

    cleared = library_watch_host.recover_library_watch_after_manual_scan(
        health_service=parts, targeted_reconciler=SimpleNamespace(replace_roots=parts.reconciler_replace_roots),
        watch_service=parts, root_definitions=ROOTS, scan_mode="manual_full_rescan", scan_started_at=50.0,
        observed_root_ids={"main"},
    )

    assert cleared == 1
    assert [name for name, _fields in parts.calls] == ["clear", "reconciler", "watcher"]
