"""A scan's whole read of the scan cache asks between its pages whether to stop.

The read is paged (scan_cache_persistence.load_snapshot_strict). A scan in the worker reads the cache twice
before its first folder: once when the job loads the library, once when the scan starts. A stop that arrives
during either must not wait for the rest of the pages.
"""
from __future__ import annotations

import logging
import threading
import time

import pytest

from music_app.services import foreground_requests, scan_cache_persistence
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_library_scan_job_postgres import _wait, _walk, _web_and_worker, worker_scan  # noqa: F401


def _seed_pages(fixture, monkeypatch, kept, entries=6):
    """Seven files in one snapshot and a page of two rows: the read needs four pages."""
    from music_app.services.library_roots import library_root_cache_identity

    files = [kept, *(fixture.entry(f"Owner/Paged {index}/01.flac", album=f"Paged {index}") for index in range(entries))]
    fixture.seed(*files)
    # The fixture saves under a name of its own; a scan reads the snapshot saved for the configured roots.
    fixture.adapter.save_snapshot({item["path"]: item for item in files}, library_root_cache_identity(fixture.config),
                                  1.0, observed_library_root_ids={root["id"] for root in fixture.roots})
    monkeypatch.setattr(scan_cache_persistence, "_SNAPSHOT_PAGE_ROWS", 2)


def _pages_read(monkeypatch):
    """Counts the pages after which the read stepped aside: a page of these tests is one step."""
    pages = []
    real = foreground_requests.step_aside

    def step_aside(*args, **kwargs):
        pages.append(time.monotonic())
        return real(*args, **kwargs)

    monkeypatch.setattr(foreground_requests, "step_aside", step_aside)
    return pages


def test_live_the_read_stops_between_two_pages_and_returns_nothing(watcher_repair_inventory, monkeypatch):  # noqa: F811
    from music_app.services.library_roots import library_root_cache_identity
    from music_app.services.scan_cache_persistence import ScanCacheReadStopped, select_scan_cache_adapter, stoppable_snapshot_read

    fixture = watcher_repair_inventory
    _seed_pages(fixture, monkeypatch, fixture.entry("Owner/Kept/01.flac", album="Kept"))
    pages = _pages_read(monkeypatch)
    adapter = select_scan_cache_adapter(fixture.config)
    identity = library_root_cache_identity(fixture.config)

    whole = adapter.load_snapshot_strict(identity)[0]
    assert len(whole) == 7 and len(pages) == 4, "unasked, the read returns every entry over four pages"

    asked = []
    for load in (adapter.load_snapshot_strict, adapter.load_snapshot):
        pages.clear()
        with stoppable_snapshot_read(lambda: (asked.append(1), len(pages) >= 1)[1]):
            with pytest.raises(ScanCacheReadStopped):
                load(identity)
        assert len(pages) == 1, "the read stopped after the page during which the stop arrived"
    assert len(asked) == 2, "one question for the one page each read got through, and none after it stopped"

    pages.clear()
    assert len(adapter.load_snapshot_strict(identity)[0]) == 7, "outside the block nothing is asked"


def test_live_a_worker_stopped_while_the_scan_job_loads_the_library_hands_the_job_back(worker_scan, monkeypatch):  # noqa: F811
    from music_app.services import state as state_service
    from music_app.services.scan_cache_persistence import select_scan_cache_adapter
    from tests.e2e.support import isolatedPostgres

    fixture, web_state, kept = worker_scan
    _seed_pages(fixture, monkeypatch, kept)
    in_first_page, release = threading.Event(), threading.Event()

    def held_step_aside(*_args, **_kwargs):
        in_first_page.set()
        release.wait(60)  # the stop arrives while the read is between its first two pages
        return 0.0

    monkeypatch.setattr(foreground_requests, "step_aside", held_step_aside)
    walked = []
    _walk(monkeypatch, fixture, {kept["path"]: kept})
    monkeypatch.setattr(state_service, "scan_music_incremental", lambda **_k: walked.append(1) or ({}, 0.0))

    def revision():
        return select_scan_cache_adapter(fixture.config).load_inventory_mutation_revision()

    before = revision()
    web, worker, _heard = _web_and_worker(fixture.config, web_state)
    try:
        assert state_service.start_background_refresh_for_state(
            web_state, fixture.config, logging.getLogger("web"), force=True, scan_mode="manual_full_rescan")
        assert in_first_page.wait(60), "the job's load of the library read its first page"
        started = time.monotonic()
        stopping = threading.Thread(target=lambda: worker.stop(timeout_seconds=30))
        stopping.start()
        time.sleep(0.3)  # the stop is requested; only now does the read go on to its next page
        release.set()
        stopping.join(40)
        elapsed = time.monotonic() - started
    finally:
        release.set()
        worker.stop(timeout_seconds=30)
        web.stop(timeout_seconds=30)

    assert elapsed < 5, f"the worker stopped in {elapsed:.1f} s without reading the rest of the cache"
    assert walked == [], "the scan itself never started"
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        [job] = connection.execute(
            "select state, attempts from ops.background_jobs where kind = 'library.scan'").fetchall()
    assert (job["state"], job["attempts"]) == ("queued", 0), "handed back, no attempt spent"
    assert revision() == before, "nothing was written"
