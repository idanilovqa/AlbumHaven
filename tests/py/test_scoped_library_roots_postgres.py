"""Saving library roots locks the host library row without blocking writers that only reference it
(FTC-LIBROOTS-023, owner 2026-12-07: "Fix it"). A save holding FOR UPDATE deadlocked with a writer whose gallery
trigger had just inserted the library's gallery_projection_state row: the writer's foreign-key check on that row
waited for the library row, and the save's own trigger waited for the writer's state row."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from threading import Event, Thread

from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore
from music_app.services.scoped_library_roots import save_scoped_roots
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

_HOST_LOCK = "from library.libraries where id=%s for"
_OVERRIDE_KEY = "lock-order-override"


def _host(fixture):
    """The host library, with an exception override to edit and, as after a reset, no gallery state row yet."""
    for root in fixture.roots:
        Path(root["path"]).mkdir(parents=True, exist_ok=True)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        library_id = connection.execute("select library_id from library.library_roots limit 1").fetchone()["library_id"]
        connection.execute("insert into library.exception_overrides(library_id, track_key) values(%s, %s)",
                           (library_id, _OVERRIDE_KEY))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("delete from library.gallery_projection_state where library_id=%s", (library_id,))
    return library_id


def _store_pausing_after_host_lock(fixture, on_locked):
    """A store whose save calls on_locked once it holds the host row, before it writes any root."""
    class Connection:
        def __init__(self, connection):
            self._connection = connection

        def execute(self, sql, params=None):
            cursor = self._connection.execute(sql, params)
            if _HOST_LOCK in sql:
                on_locked()
            return cursor

    @contextmanager
    def connect(url):
        with isolatedPostgres._connect(url) as connection:
            yield Connection(connection)

    return PostgresLibraryRootSettingsStore(fixture.config, connect=connect)


def _main_only(fixture):
    return {"main_library_roots": [fixture.roots[0]], "hoarding_library_roots": [], "new_arrivals_roots": []}


def _root_activity(fixture, library_id):
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        return {row["root_path"]: row["is_active"] for row in connection.execute(
            "select root_path, is_active from library.library_roots where library_id=%s", (library_id,))}


def test_root_save_does_not_deadlock_with_a_gallery_source_writer(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    library_id = _host(fixture)
    writer = {}

    def edit_override():
        # Its gallery trigger inserts the missing state row, whose foreign key then takes KEY SHARE on the library.
        try:
            with isolatedPostgres._connect(fixture.runtime_url) as connection:
                connection.execute("update library.exception_overrides set override_payload=%s::jsonb "
                                   "where library_id=%s and track_key=%s", ('{"exception_type": "lock-order"}', library_id, _OVERRIDE_KEY))
            writer["outcome"] = "committed"
        except Exception as error:  # the deadlock victim reports its error class
            writer["outcome"] = type(error).__name__

    def writer_mid_save():
        thread = Thread(target=edit_override)
        thread.start()
        thread.join(5)
        writer["finished_while_save_held_host"] = not thread.is_alive()
        writer["thread"] = thread

    saved = save_scoped_roots(_store_pausing_after_host_lock(fixture, writer_mid_save), _main_only(fixture),
                              library_id=library_id, media_host_library_id=library_id)
    writer.pop("thread").join(10)

    assert writer == {"finished_while_save_held_host": True, "outcome": "committed"}
    assert [root["path"] for root in saved["main_library_roots"]] == [fixture.roots[0]["path"]]
    assert _root_activity(fixture, library_id) == {fixture.roots[0]["path"]: True, fixture.roots[1]["path"]: False}
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert connection.execute("select override_payload from library.exception_overrides where library_id=%s "
                                  "and track_key=%s", (library_id, _OVERRIDE_KEY)).fetchone()["override_payload"] == {"exception_type": "lock-order"}
        assert connection.execute("select generation from library.gallery_projection_state where library_id=%s",
                                  (library_id,)).fetchone()["generation"] >= 1


def test_concurrent_root_saves_still_serialize(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    library_id = _host(fixture)
    first_locked, release_first = Event(), Event()
    order = []

    def hold_first_save():
        if not first_locked.is_set():
            first_locked.set()
            assert release_first.wait(10)

    def save(name, payload):
        save_scoped_roots(_store_pausing_after_host_lock(fixture, hold_first_save), payload,
                          library_id=library_id, media_host_library_id=library_id)
        order.append(name)

    first = Thread(target=save, args=("first", _main_only(fixture)))
    first.start()
    assert first_locked.wait(10)
    second = Thread(target=save, args=("second", {**_main_only(fixture), "hoarding_library_roots": [fixture.roots[1]]}))
    second.start()
    second.join(1)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        waiting = connection.execute("select count(*) as n from pg_stat_activity where wait_event_type='Lock' "
                                     "and datname = current_database() "
                                     "and query like %s", (f"%{_HOST_LOCK.replace('%s', '$1')}%",)).fetchone()["n"]
    assert second.is_alive() and order == [] and waiting == 1
    release_first.set()
    first.join(10)
    second.join(10)
    assert order == ["first", "second"]
    assert _root_activity(fixture, library_id) == {fixture.roots[0]["path"]: True, fixture.roots[1]["path"]: True}
