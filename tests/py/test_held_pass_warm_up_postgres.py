"""The request pools' start-up warm-up does not wait for a held pass (real Postgres, real pools).

The warm-up warms every connection of a pool and waits up to 10 s for one that is lent. A Loose Tracks build
or a journal replay holds one connection for its whole run; on a request-pool lease each made the warm-up wait
those 10 s. Each holder here is the real pass, stopped by an event while it holds its lease.
"""

from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from music_app.services import gallery_projection_postgres as gallery
from music_app.services import loose_track_store
from music_app.services import postgres_connections as pools
from music_app.services import relation_projection_postgres as relations
from music_app.services import scan_cache_persistence as persistence
from tests.e2e.support import isolatedPostgres

_WARM_WORKLOADS = ("browse", "default", "cover-references", "cover_inventory", "track-references", "save")
# Well under the 10 s a lent request connection costs the warm-up, well over one warm-up's own variation.
_ALLOWED_EXTRA_SECONDS = 4.0
_HOLDER_SECONDS = 60.0


@pytest.fixture
def config():
    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    pools.close_pools()
    try:
        yield {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}
    finally:
        pools.close_pools()


def _warm_up_seconds(database_url: str) -> float:
    def warm(connect):
        connect(database_url).execute("select 1")

    started = time.perf_counter()
    pools.prewarm_connection_pool(database_url, {workload: warm for workload in _WARM_WORKLOADS})
    return time.perf_counter() - started


@contextmanager
def _held(run_pass):
    """Runs the pass on its own thread until it stops inside its lease; yields what it saw there."""
    inside, release, seen = threading.Event(), threading.Event(), SimpleNamespace(leases_held=None, error=None)

    def stop_inside():
        seen.leases_held = pools._held.get(threading.get_ident(), 0)
        inside.set()
        release.wait(_HOLDER_SECONDS)

    def run():
        try:
            run_pass(stop_inside)
        except Exception as error:  # reported by the test, not lost on the thread
            seen.error = error
            inside.set()

    thread = threading.Thread(target=run, name="held-pass", daemon=True)
    thread.start()
    try:
        assert inside.wait(_HOLDER_SECONDS), "the pass never reached its lease"
        assert seen.error is None, f"the pass failed before it held its lease: {seen.error!r}"
        yield seen
    finally:
        release.set()
        thread.join(_HOLDER_SECONDS)
    assert not thread.is_alive(), "the pass did not end after its release"
    assert seen.error is None, f"the pass failed: {seen.error!r}"


def _stop_in_the_replay(monkeypatch, stop_inside):
    """The replay's first statement on its lease takes the publication lock: it stops just before, holding the
    lease and no lock."""
    lock_sql = relations.inventory_publication_advisory_lock_sql

    def stopping_lock_sql(*args, **kwargs):
        if threading.current_thread().name == "held-pass":
            stop_inside()
        return lock_sql(*args, **kwargs)

    monkeypatch.setattr(relations, "inventory_publication_advisory_lock_sql", stopping_lock_sql)
    monkeypatch.setattr(gallery, "start_queued_gallery_catch_up", lambda *args, **kwargs: None)


def test_the_warm_up_does_not_wait_for_a_loose_tracks_build(config, monkeypatch):
    database_url = config["ALBUM_HAVEN_APP_DATABASE_URL"]
    alone = _warm_up_seconds(database_url)
    pools.close_pools()

    def build(stop_inside):
        monkeypatch.setattr(loose_track_store, "needs_build", lambda state: True)
        monkeypatch.setattr(loose_track_store, "_build_rows", lambda *args, **kwargs: stop_inside() or 0)
        loose_track_store.LooseTrackStoreOwner(config).prepare_now()

    with _held(build) as seen:
        beside_a_build = _warm_up_seconds(database_url)

    assert seen.leases_held == 1, "the build holds its lock's lease and nothing else while its rows are written"
    assert beside_a_build < alone + _ALLOWED_EXTRA_SECONDS


def test_the_warm_up_does_not_wait_for_a_queued_journal_replay(config, monkeypatch):
    database_url = config["ALBUM_HAVEN_APP_DATABASE_URL"]
    alone = _warm_up_seconds(database_url)
    pools.close_pools()

    def drain(stop_inside):
        _stop_in_the_replay(monkeypatch, stop_inside)
        monkeypatch.setattr(gallery, "_queue", lambda config, key, action, **options: action())
        monkeypatch.setattr("music_app.services.tag_edit_catch_up.retry_waiting_catch_ups", lambda: None)
        adapter = persistence.PostgresScanCacheAdapter(config)
        adapter._after_deferred_missing_marks(None)(SimpleNamespace(track_paths=()))

    with _held(drain) as seen:
        beside_a_replay = _warm_up_seconds(database_url)

    assert seen.leases_held == 1, "the replay holds its own lease and no other"
    assert beside_a_replay < alone + _ALLOWED_EXTRA_SECONDS


def test_a_quick_scans_end_holds_nothing_else_while_its_replay_leases(config, monkeypatch):
    """The scan's publication has committed and returned its lease before the replay takes its own, so a replay
    waiting for a lease keeps no transaction open and no other connection lent."""
    def finish(stop_inside):
        _stop_in_the_replay(monkeypatch, stop_inside)
        persistence.PostgresScanCacheAdapter(config).finish_quick_scan(
            missing_paths=set(), root_identity="held-pass-roots", last_scan=1.0, observed_library_root_ids=set(),
            unreachable_scope={}, publication_commit_guard=lambda commit: commit(),
        )

    with _held(finish) as seen:
        with isolatedPostgres._connect(config["ALBUM_HAVEN_APP_DATABASE_URL"]) as observer:
            open_transactions = observer.execute(
                "select count(*) as open from pg_stat_activity where datname = current_database()"
                " and pid <> pg_backend_pid() and state like 'idle in transaction%'"
            ).fetchone()["open"]

    assert seen.leases_held == 1
    assert open_transactions == 0
