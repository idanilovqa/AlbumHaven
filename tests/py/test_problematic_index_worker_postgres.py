"""Design slice 2: in worker mode the Problematic Files pass runs as a worker job, not in web.

Web queues the pass as one job row (deduplicated); the worker's projections lane runs the same backfill and
evaluation, reports the backfill's progress on the job row, and tells web through NOTIFY album_haven_web that the
index is ready (with the first item, for web's own warm-up) or that a backfill parked. A parked backfill is never
queued again by web. Synthetic library on a throwaway database only."""
import threading
import time

import pytest

from tests.py.test_copy_folder_duplicates_postgres import _seed_copy_folder_library
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_problematic_albums import _indexed_problematic_items


@pytest.fixture
def worker_mode(watcher_repair_inventory, monkeypatch):
    from music_app.services import library_browse_postgres as browse
    from music_app.services import problematic_index

    monkeypatch.setenv("ALBUM_HAVEN_BACKGROUND_MODE", "worker")
    fixture = watcher_repair_inventory
    _seed_copy_folder_library(fixture)
    repository = browse.PostgresLibraryBrowseRepository({**fixture.config, problematic_index.ENABLED_KEY: "1"})
    # Duplicate sources resolve before the backfill evaluates them (the warm-up is off in tests).
    with repository._search_connection_context() as connection:
        browse._load_duplicate_candidate_album_ids(connection, [], repository=repository)
    url = repository._database_url
    for seen in (problematic_index._READY, problematic_index._DUPLICATES_READY, problematic_index._REASON_COUNTS_READY,
                 problematic_index._WARMED):
        seen.discard(url)
    problematic_index._PARKED_BACKFILLS.pop(url, None)
    problematic_index._RETRY_NOT_BEFORE.pop(url, None)
    yield repository
    problematic_index.wait_for_background_work()
    problematic_index._PARKED_BACKFILLS.pop(url, None)
    problematic_index._RETRY_NOT_BEFORE.pop(url, None)


def _run_web_and_worker(repository, until):
    """Web's runner (hearing announcements) and a worker running only the Problematic Files pass."""
    from music_app.services import problematic_index
    from music_app.worker import Registry, build_runner, load_registry

    heard, arrived = [], threading.Event()

    def recorded(kind, handler):
        def hear(message):
            heard.append((kind, dict(message)))
            handler(message)
            if until(heard):
                arrived.set()
        return hear

    announcements = {kind: recorded(kind, handler)
                     for kind, handler in problematic_index.web_announcements(repository._config).items()}
    web = build_runner(repository._config, mode="web", roles=(), announcements=announcements)
    only_this_pass = Registry()  # the lane's other owners are not under test
    only_this_pass.add_kind(load_registry().kinds[problematic_index.MAINTENANCE_JOB_KIND])
    worker = build_runner(repository._config, mode="worker", roles=("projections",), registry=only_this_pass)
    web.start()
    try:
        deadline = time.monotonic() + 10
        while not web._listener.listening.is_set() and time.monotonic() < deadline:
            time.sleep(0.05)
        worker.start()
        try:
            assert arrived.wait(120), f"web heard {heard}"
        finally:
            worker.stop(timeout_seconds=30)
    finally:
        web.stop(timeout_seconds=30)
    return heard


def test_live_in_worker_mode_the_pass_runs_as_a_job_and_web_hears_the_index_is_ready(worker_mode):
    from music_app.services import problematic_index
    from music_app.worker import job_store

    repository = worker_mode
    store = job_store(repository._config)
    assert problematic_index.in_progress(repository), "no ready index seen yet: work is pending"
    queued = store.live_job(problematic_index.MAINTENANCE_JOB_KIND)
    assert queued is not None and queued["state"] == "queued", "web queued the pass as a job"
    problematic_index.queue_maintenance(repository)
    assert store.live_job(problematic_index.MAINTENANCE_JOB_KIND)["id"] == queued["id"], "a second request joins it"
    assert repository._database_url not in problematic_index._QUEUED, "web runs no pass itself"

    heard = _run_web_and_worker(
        repository, until=lambda heard: any(kind == problematic_index.READY_ANNOUNCEMENT for kind, _ in heard))

    assert store.job_state(queued["id"])["state"] == "succeeded"
    listed = _indexed_problematic_items(repository._database_url, limit=50)
    assert listed, "the worker's backfill filled the index web reads"
    [ready] = [message for kind, message in heard if kind == problematic_index.READY_ANNOUNCEMENT]
    with repository._browse_connection_context() as connection:
        first = connection.execute("""select item_key from library.problematic_index_items
            order by sort_name, sort_artist, sort_year, sort_key limit 1""").fetchone()
    assert ready["first_item_key"] == first["item_key"], "web is told the first page's item to warm"
    # This worker shares web's process and set web's flags itself; a web process of its own knows only what the
    # announcement tells it.
    for seen in (problematic_index._READY, problematic_index._DUPLICATES_READY, problematic_index._REASON_COUNTS_READY):
        seen.discard(repository._database_url)
    problematic_index.web_announcements(repository._config)[problematic_index.READY_ANNOUNCEMENT](ready)
    assert not problematic_index.in_progress(repository), "web reads readiness from the announcement"
    assert store.live_job(problematic_index.MAINTENANCE_JOB_KIND) is None, "a ready index queues nothing more"


def test_live_in_worker_mode_a_status_poll_leaves_waiting_changes_to_the_worker_s_scan_until_it_ends(worker_mode):
    """The scan runs in the worker process, so web knows of it only through its job row."""
    from music_app.services import problematic_index
    from music_app.services.library_scan_job import SCAN_JOB_KIND
    from music_app.worker import job_store

    repository = worker_mode
    store = job_store(repository._config)
    problematic_index.prepare_for_serving(repository)
    with repository._connect_to_database() as connection:
        connection.execute("""select library.mark_problematic_album_dirty(library_id, id)
                              from library.local_albums order by id limit 1""")
    store.enqueue(SCAN_JOB_KIND, dedupe_key="incremental")
    scan = store.claim([SCAN_JOB_KIND], "worker-a")

    before = problematic_index.revision(repository)
    assert before is not None
    assert store.live_job(problematic_index.MAINTENANCE_JOB_KIND) is None, "queued during the worker's scan"

    store.succeed(scan)
    assert problematic_index.revision(repository) == before
    queued = store.live_job(problematic_index.MAINTENANCE_JOB_KIND)
    assert queued is not None and queued["state"] == "queued"
    problematic_index.revision(repository)
    assert store.live_job(problematic_index.MAINTENANCE_JOB_KIND)["id"] == queued["id"], "polls join the waiting pass"


def test_live_in_worker_mode_a_failed_backfill_parks_and_web_never_queues_it_again(worker_mode, monkeypatch):
    from music_app.services import problematic_index
    from music_app.worker import job_store

    repository = worker_mode
    store = job_store(repository._config)

    def failing_backfill(*_args, **_kwargs):
        raise RuntimeError("synthetic backfill failure")

    monkeypatch.setattr(problematic_index, "_backfill", failing_backfill)
    problematic_index.queue_maintenance(repository)
    queued = store.live_job(problematic_index.MAINTENANCE_JOB_KIND)
    assert queued is not None

    heard = _run_web_and_worker(
        repository, until=lambda heard: any(kind == problematic_index.PARKED_ANNOUNCEMENT for kind, _ in heard))

    [parked] = [message for kind, message in heard if kind == problematic_index.PARKED_ANNOUNCEMENT]
    assert parked == {"kind": problematic_index.PARKED_ANNOUNCEMENT,
                      "builder_version": problematic_index.BUILDER_VERSION, "error": "RuntimeError"}
    assert store.job_state(queued["id"])["state"] == "succeeded", "a park is the pass's answer, not a job retry"
    assert problematic_index.parked_backfill(repository) == {
        "builder_version": problematic_index.BUILDER_VERSION, "error": "RuntimeError"}
    problematic_index.queue_maintenance(repository)
    assert not problematic_index.in_progress(repository)
    assert store.live_job(problematic_index.MAINTENANCE_JOB_KIND) is None, "a parked backfill is never queued again"


def test_live_in_worker_mode_a_failed_pass_backs_web_off_too(worker_mode, monkeypatch):
    """A failed pass (not a backfill park) waits out the back-off before another starts. Web hears it, so its
    status polls and reads queue no job meanwhile."""
    from music_app.services import problematic_index
    from music_app.worker import job_store

    repository = worker_mode
    store = job_store(repository._config)

    def failing_pass(*_args, **_kwargs):
        raise RuntimeError("synthetic pass failure")

    monkeypatch.setattr(problematic_index, "_bring_up_to_date", failing_pass)
    problematic_index.queue_maintenance(repository)
    queued = store.live_job(problematic_index.MAINTENANCE_JOB_KIND)

    heard = _run_web_and_worker(
        repository, until=lambda heard: any(kind == problematic_index.FAILED_ANNOUNCEMENT for kind, _ in heard))

    [failed] = [message for kind, message in heard if kind == problematic_index.FAILED_ANNOUNCEMENT]
    assert failed["retry_after_seconds"] == problematic_index.RETRY_AFTER_FAILURE_SECONDS
    assert store.job_state(queued["id"])["state"] == "succeeded"
    assert problematic_index.in_progress(repository), "the index is still not ready"
    problematic_index.queue_maintenance(repository)
    assert store.live_job(problematic_index.MAINTENANCE_JOB_KIND) is None, "no job is queued during the back-off"
