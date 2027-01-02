"""A gallery header behind the relation journal catches up by key (owner, 2026-12-04: "I want the gallery to be updated
on the fly on UI, even with restore case"; migration 0344). From the change log when it covers the gap, inside the
drain or at a quick scan's end; otherwise by the batched, resumable background catch-up. Never a whole alias map and
never a whole-scope snapshot in the drain, at a scan's end or in the catch-up (BI-18)."""
from __future__ import annotations

import hashlib

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_edits_always_save_postgres import (  # noqa: F401 (live fixture and helpers)
    _generation,
    _headers,
    _journal_rows,
    _publish_custom_scopes,
    _rename,
    _rows,
    _seed_albums,
    library,
)
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)


_FORBIDDEN_CALLS: list[str] = []


@pytest.fixture(autouse=True)
def _no_forbidden_call():
    """Fails the test after it ran when forbidden work ran anywhere, even on a worker whose owner logs and swallows
    the error. The stubs raise an ordinary exception: pytest.fail's BaseException escapes a future's done-callback
    and kills the shared write executor's only worker, so every later live test in the process would time out."""
    _FORBIDDEN_CALLS.clear()
    yield
    assert not _FORBIDDEN_CALLS, f"whole-scope or whole-map work ran: {_FORBIDDEN_CALLS}"


def _forbid_whole_work(monkeypatch, *, preparation=False):
    """Counted contract: none of these may run from here on. ``preparation``: the gallery preparation itself may
    run (the refresh a snapshot save queues), but never build a scope or load the whole alias map."""
    from music_app.services import gallery_projection_postgres as gallery
    from music_app.services import library_browse_postgres as browse

    def forbidden(name):
        def refuse(*_args, **_kwargs):
            _FORBIDDEN_CALLS.append(name)
            raise AssertionError(f"whole-scope or whole-map work: {name}")
        return refuse

    for owner, name in (
        *(() if preparation else ((gallery, "_ensure_gallery_projection_ready"),)),
        (gallery, "_republish_headers_from_snapshot"),
        (gallery, "publish_gallery_projection"),
        (browse.PostgresLibraryBrowseRepository, "_load_relation_alias_maps"),
        (browse.PostgresLibraryBrowseRepository, "_read_relation_alias_maps"),
    ):
        monkeypatch.setattr(owner, name, forbidden(name))


def _membership(fixture, scope_key):
    return sorted((row["artist_id"], row["album_key"], str(row["payload"])) for row in _rows(
        fixture, """select artist_id, album_key, payload from library.gallery_membership_entries
                    where scope_key = %s""", (scope_key,)))


def _rebuilt_membership(fixture, scope_key):
    """The scope's membership as a full publication from the current sources builds it (the reference)."""
    from music_app.services import gallery_projection_postgres as gallery

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("delete from library.gallery_membership_headers where scope_key = %s", (scope_key,))
        connection.execute("delete from library.gallery_membership_entries where scope_key = %s", (scope_key,))
        connection.commit()
    gallery.ensure_gallery_projection_ready(fixture.config, connect=isolatedPostgres._connect)
    return _membership(fixture, scope_key)


def _common_scope(fixture):
    """The root scope: a common gallery scope (the ones a full publication builds), so the reference rebuild covers
    it, and the one that holds every album. Named, not the first key in order: a scope key hashes the builder
    version, so another builder's order puts a scope first that holds none of the fixture's albums (New Arrivals)."""
    from music_app.services import library_browse_postgres as browse
    from music_app.services.gallery_projection_postgres import common_gallery_scope_params, gallery_projection_scope_key

    root = gallery_projection_scope_key(browse._root_sidebar_view_state({}))
    assert {} in common_gallery_scope_params() and root in _headers(fixture), "the root scope is not published"
    return root


def _settle(fixture, timeout=30):
    """Wait for the drains the saves queued and the catch-ups they started."""
    import time

    from music_app.services import gallery_membership_catch_up

    began = time.perf_counter()
    while _journal_rows(fixture) and time.perf_counter() - began < timeout:
        time.sleep(0.01)
    from music_app.services.cache import _CACHE_WRITE_EXECUTOR

    for _ in range(3):
        _CACHE_WRITE_EXECUTOR.submit(lambda: None).result(timeout=60)
    gallery_membership_catch_up.wait_for_background_work()


def _lower(fixture, scope_key, generation):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.gallery_membership_headers set source_generation = %s where scope_key = %s",
                           (generation, scope_key))
        connection.commit()


def _covered_from(fixture, generation):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        # The log may not be started yet (no keyed publication since the library was built): start it here.
        connection.execute("""insert into library.gallery_membership_change_log_state (library_id, covered_from_generation)
                              select library_id, %(generation)s from library.gallery_projection_state
                              on conflict (library_id) do update set covered_from_generation = %(generation)s""",
                           {"generation": generation})
        connection.commit()


def _catch_up_rows(fixture):
    return _rows(fixture, "select scope_keys, after_album_key, albums_done, albums_total from library.gallery_membership_catch_up")


def test_live_a_header_the_change_log_covers_catches_up_by_key_inside_the_drain(library, monkeypatch):
    """FTC-OPS-016's shape: a header published from a snapshot older than later saves. The log holds those saves'
    albums, so the drain that finds the header behind patches them into it by key: no background catch-up."""
    _publish_custom_scopes(library)
    behind = _common_scope(library)
    old = _headers(library)[behind]
    _covered_from(library, old)  # the log is complete from the header's generation on
    _lower(library, behind, old)
    _rename(library, "Logged Rename")
    _settle(library)
    _forbid_whole_work(monkeypatch)

    _rename(library, "Caught Up By Key")
    _settle(library)

    assert _headers(library)[behind] == _generation(library), "the drain left the header behind"
    assert _catch_up_rows(library) == [], "a covered gap must not start the background catch-up"
    assert _journal_rows(library) == 0
    shown = {row["scope_key"] for row in _rows(library, """select distinct entries.scope_key
        from library.gallery_membership_entries entries join library.local_albums albums using (album_key)
        where albums.title = 'Caught Up By Key'""")}
    assert behind in shown
    monkeypatch.undo()
    assert _membership(library, behind) == _rebuilt_membership(library, behind)


def test_live_an_uncovered_gap_catches_up_in_bounded_batches_published_as_they_commit(library, monkeypatch):
    """A restored database: the header predates everything the log holds. The drain queues the background
    catch-up, which publishes the scope's albums a bounded batch per transaction, announces each batch to the live
    library (the open gallery's refresh) and reports progress, then removes its cursor."""
    from music_app.services import gallery_membership_catch_up

    _seed_albums(library, 6, tag="catch")
    _publish_custom_scopes(library)
    behind = _common_scope(library)
    _lower(library, behind, 0)  # older than the log's coverage
    monkeypatch.setattr(gallery_membership_catch_up, "CATCH_UP_BATCH_ALBUMS", 2)
    announced, progress_seen = [], []
    library.config[gallery_membership_catch_up.ANNOUNCE_CONFIG_KEY] = (
        lambda revision, keys: announced.append((revision, keys))
        or progress_seen.append(gallery_membership_catch_up.progress(library.config)))
    _forbid_whole_work(monkeypatch)

    _rename(library, "Restored And Caught Up")
    _settle(library)

    albums = _rows(library, """select count(*) as n from (select album_key from library.local_albums
        union select album_key from library.gallery_membership_entries where scope_key = %s) every_key""", (behind,))[0]["n"]
    assert _headers(library)[behind] == _generation(library)
    assert _catch_up_rows(library) == [], "the finished catch-up keeps its cursor"
    assert len(announced) == -(-albums // 2), f"{len(announced)} batches for {albums} albums of 2"
    assert all(len(keys) <= 2 for _revision, keys in announced)
    assert [revision for revision, _keys in announced] == sorted({revision for revision, _keys in announced}), (
        "each batch advances the inventory revision the open gallery refreshes to")
    # The total is counted when the catch-up starts: a key the scope drops meanwhile (the renamed album's old key)
    # is still counted and done, so the last report is complete and covers at least every album there is now.
    done, total = progress_seen[-1]
    assert done == total >= albums, progress_seen
    monkeypatch.undo()
    assert _membership(library, behind) == _rebuilt_membership(library, behind)


def test_live_the_catch_up_at_its_production_defaults_publishes_a_small_library_in_one_batch(library, monkeypatch):
    """Counted at the production pacing (250 albums, no pause), so the test-only pacing cannot hide a regression."""
    from music_app.services import gallery_membership_catch_up

    monkeypatch.delenv(gallery_membership_catch_up.PACING_BATCH_ALBUMS_ENV, raising=False)
    monkeypatch.delenv(gallery_membership_catch_up.PACING_PAUSE_MS_ENV, raising=False)
    assert gallery_membership_catch_up.pacing() == (250, 0.0)
    _seed_albums(library, 6, tag="defaults")
    _publish_custom_scopes(library)
    behind = _common_scope(library)
    _lower(library, behind, 0)
    announced = []
    library.config[gallery_membership_catch_up.ANNOUNCE_CONFIG_KEY] = lambda revision, keys: announced.append(keys)
    _forbid_whole_work(monkeypatch)

    _rename(library, "At Production Defaults")
    _settle(library)

    assert len(announced) == 1, f"{len(announced)} batches at the production batch size"
    assert _headers(library)[behind] == _generation(library)
    assert _catch_up_rows(library) == []


def test_live_a_live_restore_with_no_write_is_noticed_by_the_status_poll(library, monkeypatch):
    """Owner, 12-04: a database restored while the app runs, with no write after it, still catches up. The status
    poll's scheduled coverage check notices the uncovered header and starts the catch-up."""
    from music_app.services import gallery_membership_catch_up

    _publish_custom_scopes(library)
    behind = _common_scope(library)
    with isolatedPostgres._connect(library.setup_url) as connection:
        album_key = connection.execute("select album_key from library.local_albums limit 1").fetchone()["album_key"]
        connection.execute("delete from library.gallery_membership_entries where scope_key = %s and album_key = %s",
                           (behind, album_key))
        connection.commit()
    _lower(library, behind, 0)
    monkeypatch.setattr(gallery_membership_catch_up, "_LAST_STATUS_CHECK", {})
    _forbid_whole_work(monkeypatch)

    assert gallery_membership_catch_up.schedule_status_check(
        library.config, lambda: isolatedPostgres._connect(library.setup_url),
        library_state={"startup_warmup_complete": True, "relation_projection_ready": True})
    # The single worker runs the scheduled check, then the catch-up it starts.
    gallery_membership_catch_up._EXECUTOR.submit(lambda: None).result(timeout=60)
    gallery_membership_catch_up.wait_for_background_work()
    _settle(library)

    assert _headers(library)[behind] == _generation(library)
    assert _rows(library, "select count(*) as n from library.gallery_membership_entries where scope_key = %s and album_key = %s",
                 (behind, album_key))[0]["n"] >= 1, "the restored-away album is back in the scope"


def test_live_an_interrupted_catch_up_resumes_from_its_cursor(library, monkeypatch):
    from music_app.services import gallery_membership_catch_up as catch_up
    from music_app.services.gallery_projection_postgres import start_queued_gallery_catch_up

    _seed_albums(library, 5, tag="resume")
    _publish_custom_scopes(library)
    behind = _common_scope(library)
    _lower(library, behind, 0)
    monkeypatch.setattr(catch_up, "CATCH_UP_BATCH_ALBUMS", 2)
    batches = []
    original = catch_up.run_catch_up_batch

    def stop_after_one(config, connect, **options):
        if batches:
            raise RuntimeError("process stopped")
        batches.append(1)
        return original(config, connect, **options)

    monkeypatch.setattr(catch_up, "run_catch_up_batch", stop_after_one)
    _rename(library, "Interrupted")
    _settle(library)
    [cursor] = _catch_up_rows(library)
    assert cursor["albums_done"] == 2 and cursor["after_album_key"], cursor

    monkeypatch.setattr(catch_up, "run_catch_up_batch", original)
    _forbid_whole_work(monkeypatch)
    assert start_queued_gallery_catch_up(library.config, connect=isolatedPostgres._connect)
    catch_up.wait_for_background_work()

    assert _catch_up_rows(library) == []
    assert _headers(library)[behind] == _generation(library)
    monkeypatch.undo()
    assert _membership(library, behind) == _rebuilt_membership(library, behind)


def test_live_a_quick_scans_end_catches_lagging_headers_up_by_key_without_a_rebuild(library, monkeypatch):
    """FTC-OPS-016 at a quick scan's end: a startup preparation published from an older snapshot. The scan's end
    catches the header up from the change log, never by rebuilding the gallery scopes."""
    from music_app.services import gallery_membership_catch_up
    from music_app.services.gallery_projection_postgres import refresh_gallery_after_quick_scan

    _publish_custom_scopes(library)
    behind = _common_scope(library)
    old = _headers(library)[behind]
    _covered_from(library, old)
    _rename(library, "Before The Scan Ended")
    _settle(library)
    _lower(library, behind, old)
    _forbid_whole_work(monkeypatch)

    result = refresh_gallery_after_quick_scan(library.config, connect=isolatedPostgres._connect)
    gallery_membership_catch_up.wait_for_background_work()

    assert behind in result["caught_up"], result
    assert _headers(library)[behind] == _generation(library)
    assert _catch_up_rows(library) == []
    monkeypatch.undo()
    assert _membership(library, behind) == _rebuilt_membership(library, behind)


def _found_by_a_scan(fixture, title):
    """An album a scan published while a start-up preparation, reading an older snapshot, published the root scope
    without it: the scope is behind, and the change log names the album. Returns the scope and the album's key."""
    behind = _common_scope(fixture)
    old = _headers(fixture)[behind]
    _covered_from(fixture, old)
    found = fixture.entry("Library/Found/01.flac", album=title)
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries={found["path"]: found})
    _settle(fixture)
    [album] = _rows(fixture, "select album_key from library.local_albums where title = %s", (title,))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("delete from library.gallery_membership_entries where scope_key = %s and album_key = %s",
                           (behind, album["album_key"]))
        connection.commit()
    _lower(fixture, behind, old)
    return behind, album["album_key"]


def _shown(fixture, scope_key, album_key):
    return bool(_rows(fixture, "select 1 as shown from library.gallery_membership_entries where scope_key = %s"
                               " and album_key = %s", (scope_key, album_key)))


def _save_during_the_catch_up(monkeypatch, *saves):
    """Each of the first catch-ups finds one of the saves committed after it read the generation it publishes."""
    from music_app.services import gallery_membership_catch_up

    covered_from, waiting = gallery_membership_catch_up._covered_from, list(saves)

    def saved_meanwhile(*args):
        if waiting:
            waiting.pop(0)()
        return covered_from(*args)

    monkeypatch.setattr(gallery_membership_catch_up, "_covered_from", saved_meanwhile)
    return waiting


def test_live_a_save_during_a_quick_scans_catch_up_does_not_lose_the_scans_albums(library, monkeypatch):
    """The save moves the generation, so the database refuses the catch-up: the scan's albums still reach the
    gallery. The save's own drain is held back: it is another process's, or a writer's that queues none."""
    from music_app.services import gallery_projection_postgres as gallery

    _publish_custom_scopes(library)
    behind, found = _found_by_a_scan(library, "Found By The Scan")
    assert not _shown(library, behind, found)
    waiting = _save_during_the_catch_up(monkeypatch, lambda: _rename(library, "Saved Meanwhile"))
    monkeypatch.setattr(gallery, "_queue", lambda *_args, **_options: None)

    result = gallery.refresh_gallery_after_quick_scan(library.config, connect=isolatedPostgres._connect)

    assert waiting == [], "the save ran during the catch-up"
    assert _shown(library, behind, found), f"the scan's album is missing on the gallery: {result}"
    assert _headers(library)[behind] == _generation(library)


def _move_the_generation(fixture):
    """What a writer that journals nothing leaves: a newer generation, and no drain that follows."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.gallery_projection_state set generation = generation + 1")
        connection.commit()


def test_live_a_catch_up_refused_each_time_is_the_next_relation_drains(library, monkeypatch, caplog):
    """Three tries and no more; then the drain it queued brings the scan's albums, though no album is journaled."""
    from music_app.services import gallery_projection_postgres as gallery

    _publish_custom_scopes(library)
    behind, found = _found_by_a_scan(library, "Found By A Busy Scan")
    waiting = _save_during_the_catch_up(monkeypatch, *[lambda: _move_the_generation(library)] * 4)
    queued = []
    monkeypatch.setattr(gallery, "_queue", lambda _config, key, action, **_options: queued.append((key, action)))

    result = gallery.refresh_gallery_after_quick_scan(library.config, connect=isolatedPostgres._connect)

    assert result["refused"] and len(waiting) == 1, "three tries"
    assert not _shown(library, behind, found)
    assert "refused 3 times" in caplog.text
    [(key, drain)] = queued
    waiting.clear()
    assert key == "drain" and not _journal_rows(library)
    drain()
    assert _shown(library, behind, found)
    assert _headers(library)[behind] == _generation(library)
    assert not gallery._REFUSED_CATCH_UPS


def test_live_a_catch_up_no_save_disturbs_runs_once(library, monkeypatch):
    """Counted: a quick scan's end without a refused catch-up sends these statements and no more."""
    import warnings

    import psycopg

    from music_app.services import gallery_projection_postgres as gallery

    _publish_custom_scopes(library)
    behind, found = _found_by_a_scan(library, "Found Undisturbed")
    sent, execute = [], psycopg.Connection.execute

    def counted(connection, query, *args, **options):
        sent.append(str(query))
        return execute(connection, query, *args, **options)

    monkeypatch.setattr(psycopg.Connection, "execute", counted)
    result = gallery.refresh_gallery_after_quick_scan(library.config, connect=isolatedPostgres._connect)
    monkeypatch.undo()

    # A warning reaches the log of a parallel run too; what a worker prints does not.
    warnings.warn(f"undisturbed catch-up statements: {len(sent)}", stacklevel=1)
    assert result["caught_up"] and result["refused"] == [] and _shown(library, behind, found)
    assert sum("library.patch_gallery_membership(" in query for query in sent) == 1
    [log_read] = [query for query in sent if "from library.gallery_membership_change_log log" in query]
    assert "library.local_albums" not in log_read, "the albums' current keys are read only after a refusal"


def test_live_a_steady_quick_scan_leaves_no_header_behind(library):
    """Measured (owner, 12-04): with no startup preparation running, the keyed drain a quick scan runs leaves no
    gallery header behind, so its end has nothing to catch up."""
    from music_app.services.gallery_projection_postgres import refresh_gallery_after_quick_scan

    _publish_custom_scopes(library)
    _rename(library, "A Steady Scan")
    _settle(library)
    result = refresh_gallery_after_quick_scan(library.config, connect=isolatedPostgres._connect)

    print("quick scan end, headers caught up:", len(result["caught_up"]), "queued:", len(result["queued"]))
    assert result == {"caught_up": [], "queued": [], "refused": []}


def _inventory_revision(fixture):
    return int(_rows(fixture, """select coalesce(nullif(metadata ->> 'inventory_mutation_revision', '')::bigint, 0) as n
                                 from library.libraries where library_kind = 'local' limit 1""")[0]["n"])


# A scope key hashes its builder version (gallery_projection_scope_key), so an older builder's header keeps a key of
# its own that no current publication replaces.
OLDER_BUILDER_SCOPE = hashlib.sha256(b"root-gallery-v0").hexdigest()


def test_live_a_header_of_an_older_builder_never_restarts_the_catch_up(library):
    """Owner, 12-08 (Sandbox1: the inventory revision moved four times a second, every open page reloaded). A
    header an older gallery builder left behind is never served and never patched (the catch-up patches only the
    current builder's headers), so it stayed "uncovered" for ever: every status poll's coverage check restarted a
    whole-library catch-up, whose every 250-album batch moved the inventory revision. The coverage check counts
    only the headers the catch-up can bring up to date: with none behind, it starts nothing and moves nothing."""
    from music_app.services import gallery_membership_catch_up as catch_up

    _publish_custom_scopes(library)
    _settle(library)
    with isolatedPostgres._connect(library.setup_url) as connection:
        connection.execute("""insert into library.gallery_membership_headers
            select library_id, %s, 0, 'root-gallery-v0', revision, view_state, 0, 0
            from library.gallery_membership_headers limit 1""", (OLDER_BUILDER_SCOPE,))
        connection.commit()
    current = _generation(library)
    assert all(generation == current for scope, generation in _headers(library).items()
               if scope != OLDER_BUILDER_SCOPE), _headers(library)
    before = _inventory_revision(library)
    connect = lambda: isolatedPostgres._connect(library.setup_url)  # noqa: E731

    for check in range(3):
        started = catch_up.check_coverage(library.config, connect)
        catch_up.wait_for_background_work()
        assert not started, f"coverage check {check + 1} restarted the catch-up for a header it cannot patch"
    assert _catch_up_rows(library) == []
    assert _inventory_revision(library) == before, "nothing changed, yet the inventory revision moved"


def test_live_a_catch_up_batch_waits_for_a_save_instead_of_deadlocking_it(library):
    """PR Gates on a6a06f016 (edit-tags-split-merge, Cycle 5 merge): a save deadlocked with a background catch-up
    batch and stayed "finishing". The save holds the inventory lock and has moved the inventory revision (the
    libraries row) when its album write invalidates the gallery (the gallery_projection_state row). The batch took
    the state row first (patch_gallery_membership locks it) and then waited for the libraries row to move the
    revision. A batch now waits for the inventory lock, as every other inventory writer does, before it reads or
    locks anything: it runs after the save commits and both succeed."""
    import threading
    import time

    from music_app.services import gallery_membership_catch_up as catch_up
    from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql
    from music_app.services.scan_cache_persistence import _increment_inventory_mutation_revision_sql

    _seed_albums(library, 4, tag="deadlock")
    _publish_custom_scopes(library)
    _settle(library)
    behind = _common_scope(library)
    _lower(library, behind, 0)
    library_id = int(_rows(library, "select library_id from library.gallery_projection_state limit 1")[0]["library_id"])
    with isolatedPostgres._connect(library.setup_url) as connection:
        catch_up._queue_catch_up(connection, library_id, [behind])
        connection.commit()
    album_id = int(_rows(library, "select min(id) as id from library.local_albums where title like %s", ("deadlock album %",))[0]["id"])
    connect = lambda: isolatedPostgres._connect(library.setup_url)  # noqa: E731
    outcome = {}

    def batch():
        try:
            outcome["more"] = catch_up.run_catch_up_batch(library.config, connect)
        except Exception as error:  # noqa: BLE001 (reported by the assertion below)
            outcome["error"] = error

    with isolatedPostgres._connect(library.setup_url) as save, isolatedPostgres._connect(library.setup_url) as watcher:
        save.execute("set lock_timeout = '10s'")
        save_pid = save.execute("select pg_backend_pid() as pid").fetchone()["pid"]
        save.execute(inventory_publication_advisory_lock_sql())
        save.execute(_increment_inventory_mutation_revision_sql())
        worker = threading.Thread(target=batch, daemon=True)
        worker.start()
        waits, began = [], time.perf_counter()
        while not waits and worker.is_alive() and time.perf_counter() - began < 15:
            waits = [row["locktype"] for row in watcher.execute(
                """select locktype from pg_locks where not granted and pid <> %s
                   and pid in (select pid from pg_stat_activity where datname = current_database())""",
                (save_pid,)).fetchall()]
            if not waits:
                time.sleep(0.05)
        assert waits == ["advisory"], f"the catch-up batch waited on {waits or 'nothing'} instead of the inventory lock"
        save.execute("update library.local_albums set title = 'deadlock renamed' where id = %s", (album_id,))
        save.commit()
        worker.join(30)

    assert not worker.is_alive(), "the catch-up batch never finished"
    assert "error" not in outcome, f"the catch-up batch failed: {outcome.get('error')!r}"
    assert _rows(library, "select title from library.local_albums where id = %s", (album_id,))[0]["title"] == "deadlock renamed"


def _refresh_after_a_snapshot_save(fixture, connect=None):
    """The refresh a snapshot save queues (a full scan's publication, a hydration repair): run to its end."""
    from music_app.services.gallery_projection_postgres import schedule_full_gallery_projection_refresh
    from music_app.services import gallery_membership_catch_up

    result = schedule_full_gallery_projection_refresh(fixture.config, connect=connect or isolatedPostgres._connect).result(
        timeout=120)
    gallery_membership_catch_up.wait_for_background_work()
    return result


def _lag_one_common_header_the_log_covers(fixture, title, behind=None):
    """A common header (``behind``, by default the first) a generation behind a save the change log holds: the
    shape a scan's snapshot save finds when start-up's preparation or another writer published before it."""
    behind = behind or _common_scope(fixture)
    old = _headers(fixture)[behind]
    _covered_from(fixture, old)
    _rename(fixture, title)
    _settle(fixture)
    _lower(fixture, behind, old)
    return behind


def test_live_the_refresh_a_snapshot_save_queues_catches_a_lagging_header_up_by_key(library, monkeypatch):
    """Backlog 2026-12-09 (owner: "Own the fix, build the guard"): the refresh a full scan's snapshot save queues
    catches a lagging header up from the change log. It never rebuilds the scope from a whole snapshot and never
    loads the whole alias map; only a scope without a header is built whole."""
    _publish_custom_scopes(library)
    behind = _lag_one_common_header_the_log_covers(library, "Saved Before The Scan Published")
    _forbid_whole_work(monkeypatch, preparation=True)

    result = _refresh_after_a_snapshot_save(library)

    assert result == {"built": 1}, result
    assert _headers(library)[behind] == _generation(library), "the refresh left the header behind"
    assert _catch_up_rows(library) == [], "a covered gap must not start the background catch-up"
    monkeypatch.undo()
    assert _membership(library, behind) == _rebuilt_membership(library, behind)


def test_live_the_refresh_a_snapshot_save_queues_hands_an_uncovered_gap_to_the_background_catch_up(library, monkeypatch):
    """A header older than the change log covers (a restored database): the refresh queues the batched background
    catch-up, with its progress on /status, instead of rebuilding the scope."""
    _seed_albums(library, 5, tag="snapshot-save")
    _publish_custom_scopes(library)
    behind = _common_scope(library)
    _lower(library, behind, 0)
    _forbid_whole_work(monkeypatch, preparation=True)

    _refresh_after_a_snapshot_save(library)

    assert _headers(library)[behind] == _generation(library), "the background catch-up left the header behind"
    assert _catch_up_rows(library) == []
    monkeypatch.undo()
    assert _membership(library, behind) == _rebuilt_membership(library, behind)


def test_live_in_worker_mode_the_catch_up_runs_as_a_worker_job_and_web_hears_each_batch(library, monkeypatch):
    """Design slice 2: in worker mode the drain queues the catch-up as a job instead of running it in web. The
    worker's projections lane runs the same batches from the cursor row, each batch announces its revision to
    web inside its transaction (NOTIFY album_haven_web), and web's runner applies it to the live library."""
    import threading
    import time

    from music_app.services import gallery_membership_catch_up as catch_up
    from music_app.worker import Registry, build_runner, job_store, load_registry

    monkeypatch.setenv("ALBUM_HAVEN_BACKGROUND_MODE", "worker")
    _seed_albums(library, 6, tag="worker")
    _publish_custom_scopes(library)
    behind = _common_scope(library)
    _lower(library, behind, 0)
    monkeypatch.setattr(catch_up, "CATCH_UP_BATCH_ALBUMS", 2)
    store = job_store(library.config)
    in_process = []
    library.config[catch_up.ANNOUNCE_CONFIG_KEY] = lambda revision, keys: in_process.append(revision)

    _rename(library, "Caught Up By The Worker")
    _settle(library)
    [queued] = [job for job in store.live_jobs() if job["kind"] == catch_up.CATCH_UP_JOB_KIND]
    assert queued["state"] == "queued" and _catch_up_rows(library), "web queued the job and ran no batch itself"

    heard, all_heard = [], threading.Event()
    albums = _rows(library, """select count(*) as n from (select album_key from library.local_albums
        union select album_key from library.gallery_membership_entries where scope_key = %s) every_key""", (behind,))[0]["n"]
    batches = -(-albums // 2)

    def hear(message):
        heard.append(int(message["revision"]))
        if len(heard) >= batches:
            all_heard.set()

    web = build_runner(library.config, mode="web", roles=(), announcements={catch_up.INVENTORY_REVISION_ANNOUNCEMENT: hear})
    only_catch_up = Registry()  # this lane's other owners (the Loose Tracks store) are not under test
    only_catch_up.add_kind(load_registry().kinds[catch_up.CATCH_UP_JOB_KIND])
    worker = build_runner(library.config, mode="worker", roles=("projections",), registry=only_catch_up)
    _forbid_whole_work(monkeypatch)
    web.start()
    try:
        deadline = time.monotonic() + 10
        while not web._listener.listening.is_set() and time.monotonic() < deadline:
            time.sleep(0.05)
        worker.start()
        try:
            deadline = time.monotonic() + 60
            while store.job_state(queued["id"])["state"] != "succeeded" and time.monotonic() < deadline:
                time.sleep(0.1)
            assert all_heard.wait(10), f"web heard {len(heard)} of {batches} batches"
        finally:
            worker.stop(timeout_seconds=30)
    finally:
        web.stop(timeout_seconds=30)

    assert store.job_state(queued["id"])["state"] == "succeeded"
    assert in_process == [], "the worker announced through Postgres, not through this process's callback"
    assert heard == sorted(set(heard)), "each batch advances the revision web refreshes to"
    assert _catch_up_rows(library) == [] and _headers(library)[behind] == _generation(library)
    monkeypatch.undo()
    assert _membership(library, behind) == _rebuilt_membership(library, behind)


REFRESH = "py:services/gallery_projection_postgres.py#schedule_full_gallery_projection_refresh"


def test_live_the_refresh_a_snapshot_save_queues_reads_no_more_at_production_size(library):
    """R1 (6.5): the default scope's header (every album) lagging one save behind, caught up after a snapshot
    save, makes Postgres read the same inventory rows with 20 albums as with the production-calibration library's
    14,000. A whole-scope rebuild reads every album inside the server: the unmeasured setup build proves the
    counter sees that."""
    from music_app.services import library_browse_postgres as browse
    from music_app.services.gallery_projection_postgres import gallery_projection_scope_key
    from tests.py.bounded_interactions import CountingConnection, OperationCounts, _checked_in_entries, measure_scale_pair
    from tests.py.test_edits_always_save_postgres import INVENTORY_TABLES

    inventory_reads = f"""select coalesce(sum(coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0)), 0)::bigint as n
        from pg_stat_xact_user_tables where schemaname || '.' || relname in ({", ".join(f"'{t}'" for t in INVENTORY_TABLES)})"""

    class InventoryCounting(CountingConnection):
        """Also counts the inventory rows Postgres read for this connection's own transactions: read from the
        transaction's statistics just before it ends, so no other backend's late-reported reads land in it."""

        def _add_inventory_reads(self):
            if not self._connection.closed and self._connection.info.transaction_status != 0:  # inside a transaction
                self._counts.inventory_rows_read += int(self._connection.execute(inventory_reads).fetchone()["n"])

        def commit(self):
            self._add_inventory_reads()
            return self._connection.commit()

        def rollback(self):
            self._add_inventory_reads()
            return self._connection.rollback()

        def __exit__(self, *exc):
            self._add_inventory_reads()
            return super().__exit__(*exc)

    default_scope = gallery_projection_scope_key(browse._root_sidebar_view_state({}))
    seeded = [0]

    def refresh_counted(counts):
        return _refresh_after_a_snapshot_save(
            library, connect=lambda *args, **kwargs: InventoryCounting(isolatedPostgres._connect(*args, **kwargs), counts))

    def run(albums):
        _seed_albums(library, albums - seeded[0], tag=f"scale-{albums}")
        seeded[0] = albums
        # The seed's reconciliation queues gallery work: it finishes before the measured refreshes start.
        _settle(library)
        with isolatedPostgres._connect(library.setup_url) as connection:
            connection.execute("delete from library.gallery_membership_entries")
            connection.execute("delete from library.gallery_membership_headers")
            connection.commit()
        whole = OperationCounts()
        refresh_counted(whole)  # setup: the scopes' one-time builds
        assert whole.inventory_rows_read >= albums, f"the whole build read {whole.inventory_rows_read} rows for {albums} albums"
        behind = _lag_one_common_header_the_log_covers(library, f"Scale {albums}", default_scope)
        assert _headers(library)[behind] < _generation(library), "nothing left to catch up: the contract measures nothing"
        counts = OperationCounts()
        result = refresh_counted(counts)
        print(f"{albums} albums: {counts.sql_statements} statements, {counts.returned_rows} rows returned, "
              f"{counts.inventory_rows_read} inventory rows read")
        assert result == {"built": 1}, result
        assert _headers(library)[behind] == _generation(library) and _catch_up_rows(library) == []
        return counts

    entry = _checked_in_entries()[REFRESH]
    measure_scale_pair(
        interaction_id=REFRESH,
        small=entry["cardinalities"]["small"],
        large=entry["cardinalities"]["production"],
        run=run,
        budgets=entry["budgets"],
        growth=(entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]),
    )


def test_live_a_scope_a_save_superseded_while_it_was_built_is_built_again_at_the_new_generation(library, monkeypatch):
    """FTC-OPS-016 (PR Gates 48374804098): start-up builds a scope that has no header while a scan publishes. The
    scan's commit moves the generation between the scope's read and its publication, so the publication is refused.
    The preparation checks that scope again at the new generation, once, and builds it, never leaving it without a
    header. (A scope whose header the save left behind is start-up's existing work, whatever it does with it.)"""
    from music_app.services import gallery_projection_postgres as gallery

    _publish_custom_scopes(library)
    missing = _common_scope(library)
    with isolatedPostgres._connect(library.setup_url) as connection:
        connection.execute("delete from library.gallery_membership_headers where scope_key = %s", (missing,))
        connection.execute("delete from library.gallery_membership_entries where scope_key = %s", (missing,))
        connection.commit()
    publish = gallery.publish_gallery_projection
    published = []

    def publish_after_a_save(config, context, view_state, snapshot, **options):
        scope_key = gallery.gallery_projection_scope_key(view_state)
        if scope_key == missing and not published:
            _rename(library, "Saved While The Scope Was Built")
        published.append((scope_key, publish(config, context, view_state, snapshot, **options)))
        return published[-1][1]

    monkeypatch.setattr(gallery, "publish_gallery_projection", publish_after_a_save)
    gallery.ensure_gallery_projection_ready(library.config, connect=isolatedPostgres._connect)
    _settle(library)
    monkeypatch.undo()

    assert published[0] == (missing, False), f"the save did not supersede the build: {published}"
    assert {scope for scope, _ in published} == {missing}, f"a scope that has a header was rebuilt whole: {published}"
    assert _headers(library).get(missing) == _generation(library), "the superseded scope was left without a header"
    assert [built for scope, built in published if scope == missing] == [False, True], \
        f"the refused scope was not built again exactly once: {published}"
    assert _membership(library, missing) == _rebuilt_membership(library, missing)


def _forget_the_change_log(fixture):
    """A library whose change log was never started: no state row, no logged change."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("delete from library.gallery_membership_change_log")
        connection.execute("delete from library.gallery_membership_change_log_state")
        connection.commit()


def _rename_with_the_replay_open(fixture, monkeypatch, title):
    """The save commits; the replay it queues waits until the test asks for it."""
    from music_app.services import gallery_projection_postgres as gallery

    with monkeypatch.context() as held:
        held.setattr(gallery, "queue_journaled_relation_drain", lambda *_args, **_kwargs: None)
        _rename(fixture, title)
    assert _journal_rows(fixture), "the save's replay is not open"


def test_live_a_save_whose_replay_is_still_open_starts_no_catch_up(library, monkeypatch):
    """A save moves the gallery generation when it commits; its own replay brings the scopes up to it a moment later.
    On a library whose change log was never started, a coverage check in between took every scope for outdated and
    started a catch-up of the whole library, which then held the inventory lock against the next save. The journal
    names the generation before the save: no scope at it is behind. One below it is, during the replay and after."""
    from music_app.services import gallery_membership_catch_up as catch_up
    from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain

    _publish_custom_scopes(library)
    _settle(library)
    _forget_the_change_log(library)
    connect = lambda: isolatedPostgres._connect(library.setup_url)  # noqa: E731
    before = _generation(library)
    _rename_with_the_replay_open(library, monkeypatch, "Saved Between Two Checks")
    assert _generation(library) > before, "the save did not move the gallery generation"
    assert set(_headers(library).values()) == {before}

    assert not catch_up.check_coverage(library.config, connect), "a save's open replay started a whole-library catch-up"
    assert _catch_up_rows(library) == []

    queue_journaled_relation_drain(library.config, connect=isolatedPostgres._connect)
    _settle(library)
    assert set(_headers(library).values()) == {_generation(library)}
    assert not catch_up.check_coverage(library.config, connect)


@pytest.mark.parametrize("replay_open", [True, False], ids=["replay-open", "after-the-replay"])
def test_live_a_scope_behind_the_open_replay_still_starts_the_catch_up(library, monkeypatch, replay_open):
    from music_app.services import gallery_membership_catch_up as catch_up

    _publish_custom_scopes(library)
    _settle(library)
    behind = _common_scope(library)
    if replay_open:
        _rename_with_the_replay_open(library, monkeypatch, "Saved With A Scope Behind")
    _forget_the_change_log(library)
    _lower(library, behind, 0)
    started = []
    monkeypatch.setattr(catch_up, "start_queued_catch_up", lambda *_a: started.append(1) or True)

    assert catch_up.check_coverage(library.config, lambda: isolatedPostgres._connect(library.setup_url))
    assert started == [1]
    assert [list(row["scope_keys"]) for row in _catch_up_rows(library)] == [[behind]]
