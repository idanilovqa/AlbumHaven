"""A tag save and the background gallery catch-up never deadlock (PR Gates run 48681021675, FTC-TAGS-031P).

A structural save takes the inventory lock, and its one statement updates the library row (the inventory
revision). The gallery invalidation trigger then locks the gallery state row, when that statement ends. A
catch-up batch locked the state row first (in its membership publication) and then the library row (its own
revision bump), without the inventory lock. With both in flight, each waited on the other, and Postgres
aborted the save. Every writer that bumps the inventory revision now takes the inventory lock first, the
catch-up included, so the two run one after the other.
"""
from __future__ import annotations

import time
from threading import Event, Thread

from tests.e2e.support import isolatedPostgres
from tests.py.test_edits_always_save_postgres import (  # noqa: F401 (live fixture and helpers)
    _album_titles,
    _headers,
    _hold_background_owners,
    _publish_custom_scopes,
    _rename,
    _rows,
    library,
)
from tests.py.test_gallery_membership_catch_up_postgres import _common_scope, _lower
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

WAIT_SECONDS = 30


class _PausedBeforeRevisionBump:
    """The catch-up batch's connection: it stops right before its inventory revision bump, its publication
    (and the gallery state row lock) done, until the test releases it."""

    def __init__(self, connection, bump_sql, paused, release):
        self._connection = connection
        self._bump_sql = bump_sql
        self._paused = paused
        self._release = release

    def execute(self, query, *args, **kwargs):
        if query == self._bump_sql:
            self._paused.set()
            assert self._release.wait(WAIT_SECONDS), "the test never released the catch-up batch"
        return self._connection.execute(query, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._connection, name)

    def __enter__(self):
        self._connection.__enter__()
        return self

    def __exit__(self, *exc):
        return self._connection.__exit__(*exc)


def _inventory_revision(fixture):
    return int(_rows(fixture, """select coalesce((metadata->>'inventory_mutation_revision')::bigint, 0) as revision
        from library.libraries where library_kind = 'local' limit 1""")[0]["revision"])


def _waiting_locks(fixture):
    return int(_rows(fixture, "select count(*) as n from pg_locks where not granted"
                     " and pid in (select pid from pg_stat_activity where datname = current_database())")[0]["n"])


def _run(errors, results, name, work):
    def target():
        try:
            results[name] = work()
        except BaseException as error:  # reported by the test, from the main thread
            errors[name] = error
    thread = Thread(target=target, name=name, daemon=True)
    thread.start()
    return thread


def test_live_a_save_and_a_catch_up_batch_in_flight_together_both_commit(library, monkeypatch):
    from music_app.services import gallery_membership_catch_up
    from music_app.services.scan_cache_persistence import _increment_inventory_mutation_revision_sql

    _publish_custom_scopes(library)
    behind = _common_scope(library)
    _lower(library, behind, 0)  # older than the change log covers: only the background catch-up publishes it
    with isolatedPostgres._connect(library.setup_url) as connection:
        library_id = int(connection.execute("select library_id from library.gallery_projection_state").fetchone()["library_id"])
        gallery_membership_catch_up._queue_catch_up(connection, library_id, [behind])
        connection.commit()
    _hold_background_owners(monkeypatch)  # the save starts no drain or catch-up of its own
    revision_before = _inventory_revision(library)
    paused, release = Event(), Event()
    bump_sql = _increment_inventory_mutation_revision_sql()
    errors, results = {}, {}
    save = None

    catch_up = _run(errors, results, "catch-up", lambda: gallery_membership_catch_up.run_catch_up_batch(
        library.config, lambda: _PausedBeforeRevisionBump(
            isolatedPostgres._connect(library.runtime_url), bump_sql, paused, release)))
    try:
        assert paused.wait(WAIT_SECONDS), f"the catch-up batch never reached its revision bump: {errors}"
        save = _run(errors, results, "save", lambda: _rename(library, "Saved During Catch-Up"))
        began = time.perf_counter()
        # The save now waits on the batch: on the inventory lock, or (the deadlock) on the gallery state row.
        while not _waiting_locks(library) and save.is_alive() and time.perf_counter() - began < WAIT_SECONDS:
            time.sleep(0.01)
        assert save.is_alive() and _waiting_locks(library), f"the save never waited on the catch-up batch: {errors}"
    finally:
        release.set()
        catch_up.join(WAIT_SECONDS * 2)
        if save is not None:
            save.join(WAIT_SECONDS * 2)

    assert not catch_up.is_alive() and not save.is_alive(), "a transaction is still waiting"
    assert errors == {}, f"a transaction failed: {errors!r}"
    assert results["save"]["track_rows_updated"] == 3
    assert _album_titles(library) == {"Saved During Catch-Up"}, "the save's rows did not commit"
    cursor = _rows(library, "select albums_done from library.gallery_membership_catch_up")
    assert cursor == [] or int(cursor[0]["albums_done"]) > 0, "the catch-up batch did not commit its progress"
    assert _headers(library)[behind] > 0, "the catch-up batch did not publish the lagging header"
    assert _inventory_revision(library) == revision_before + 2, "each transaction bumps the revision once"
