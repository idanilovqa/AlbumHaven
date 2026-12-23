"""Edits always save (owner, 2026-11-22: "Any edits user makes should be saved despite any background indexing
or rescanning").

A user's write commits its own rows and hands its albums to the relation owner. It is never refused because
another transaction holds a library-wide marker or the baseline isn't ready, never waits for or runs a full
gallery preparation, and never drains a marker it doesn't own (6.5's four reds, a-d).
"""
from __future__ import annotations

import re
import shutil
import time
from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _finish_live_reconciliation, watcher_repair_inventory,
)

ALBUM = "Saved Album"


@pytest.fixture
def library(watcher_repair_inventory):
    """The save leases from the app's connection pool, as production's adapter does, so the drain it queues
    inherits pooled connections, not a fresh connection per call. R4 polls over one connection opened here,
    before any save, so neither a connection opened after the commit nor one per poll counts as gap
    (12-08: on a loaded Windows machine fresh opens took 100-220 ms each and made most of the R4 gap)."""
    from music_app.services import postgres_connections
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    fixture = watcher_repair_inventory
    fixture.adapter = PostgresScanCacheAdapter(fixture.config)
    fixture.tracks = [fixture.entry(f"Owner/{ALBUM}/{number:02}.flac", album=ALBUM) for number in (1, 2, 3)]
    fixture.seed(*fixture.tracks)
    with isolatedPostgres._connect(fixture.setup_url) as poll_connection:
        poll_connection.autocommit = True
        fixture.poll_connection = poll_connection
        yield fixture
    # A queued drain may still hold a lease: the next test's baseline reset must find no pooled backend.
    isolatedPostgres.quiesce_background_executors()
    postgres_connections.close_pools()


def _rows(fixture, sql, params=(), *, connection=None):
    if connection is not None:
        cursor = connection.execute(sql, params)
        return cursor.fetchall() if cursor.description is not None else []
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        cursor = connection.execute(sql, params)
        return cursor.fetchall() if cursor.description is not None else []


def _library_id(fixture):
    return _rows(fixture, "select id from library.libraries where library_kind = 'local' limit 1")[0]["id"]


def _hold_background_owners(monkeypatch):
    """Record, instead of run, the background owners a write queues (the journal owner's drain and the
    gallery refresh), so a check observes the user's write alone and never races its owner. ``run_owners``
    then runs what was recorded, as the owners would have, after the write committed."""
    from music_app.services import gallery_projection_postgres
    from music_app.services.cache import _CACHE_WRITE_EXECUTOR

    class Queued(list):
        pass

    schedule_refresh = gallery_projection_postgres._schedule_gallery_projection_refresh
    queued = Queued()

    def run_owners():
        for kwargs in queued:
            schedule_refresh(kwargs.pop("config"), **kwargs)
        queued.clear()
        for _ in range(3):
            _CACHE_WRITE_EXECUTOR.submit(lambda: None).result(timeout=60)

    monkeypatch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain",
                        lambda config, **_kwargs: queued.append({"config": config, "incremental_membership": True}))
    monkeypatch.setattr(gallery_projection_postgres, "_schedule_gallery_projection_refresh",
                        lambda config, **kwargs: queued.append({"config": config, **kwargs}))
    queued.run_owners = run_owners
    return queued


def _hold_library_wide_marker(fixture, monkeypatch):
    """Another transaction journals a library-wide change (album 0, as a detached-track write does) and
    commits it. Its owner hasn't drained it yet; the user's write alone is observed."""
    queued = _hold_background_owners(monkeypatch)
    _rows(fixture, "select library.mark_relation_album_dirty(%s, 0)", (_library_id(fixture),))
    assert _markers(fixture) == 1
    return queued


def _owner_drain_clears_marker(fixture, queued):
    """6.5's ruling (A): the journaled drain owns marker 0. The save's transaction left it (asserted before
    this); the drain the save queued runs after commit, off the save's path, and clears it."""
    assert queued, "The write queued no drain for marker 0's owner."
    queued.run_owners()
    assert _markers(fixture) == 0, "The drain the write queued left marker 0."


def _markers(fixture):
    return _rows(fixture, "select count(*) as n from library.local_relation_dirty_albums where album_id <= 0")[0]["n"]


def _rename(fixture, title, *, adapter=None):
    """A structural Edit Tags save as the route runs it: validation, then persistence."""
    adapter = adapter or fixture.adapter
    previous = {entry["path"]: dict(entry) for entry in fixture.tracks}
    updated = {path: {**entry, "album": title} for path, entry in previous.items()}
    options = dict(changed_paths=set(previous), previous_file_entries=previous, updated_file_entries=updated,
                   changed_field_names={"album"})
    adapter.validate_structural_tag_edit(**options)
    result = adapter.persist_structural_tag_edit(**options)
    fixture.tracks = list(updated.values())
    return result


def _album_titles(fixture):
    return {row["title"] for row in _rows(fixture, """
        select distinct albums.title from library.local_albums albums
        join library.local_tracks tracks on tracks.album_id = albums.id
        join library.local_track_files files on files.track_id = tracks.id
        where files.scan_cache_stale is false""")}


# (a2) A save that leaves an artist with nothing retires it in the save's own transaction (0431): the artist is
# gone and its album shows the new artist at the commit. Like every save, it leaves its albums, and the marker
# the deletion journals (0316), to the drain it queues (R4).

def _reattribute(fixture, artist):
    """A structural Edit Tags save giving every track of the album another artist and album artist."""
    previous = {entry["path"]: dict(entry) for entry in fixture.tracks}
    updated = {path: {**entry, "artist": artist, "album_artist": artist, "artists": [artist]}
               for path, entry in previous.items()}
    options = dict(changed_paths=set(previous), previous_file_entries=previous, updated_file_entries=updated,
                   changed_field_names={"artist", "album_artist"})
    fixture.adapter.validate_structural_tag_edit(**options)
    result = fixture.adapter.persist_structural_tag_edit(**options)
    fixture.tracks = list(updated.values())
    return result


def _artist_named(fixture, name):
    return _rows(fixture, "select id from library.local_artists where name = %s", (name,))


def _album_artist(fixture, title):
    return {row["name"] for row in _rows(fixture, """select artists.name from library.local_albums albums
        join library.local_artists artists on artists.id = albums.artist_id where albums.title = %s""", (title,))}


def test_live_a_save_that_empties_an_artist_retires_it_at_its_commit(library, monkeypatch):
    queued = _hold_background_owners(monkeypatch)
    assert _artist_named(library, "Owner"), "The fixture's album has no artist of its own to empty."

    result = _reattribute(library, "Guest")

    # Before any drain: the commit alone retired the artist and shows the album under its new one.
    assert not result.get("relation_publication_deferred"), "The save's publication deferred to the journal owner."
    assert not _artist_named(library, "Owner"), "The emptied artist was not retired at the save's commit."
    assert _album_artist(library, ALBUM) == {"Guest"}, "The album did not show its new artist at the commit."
    assert any(kwargs.get("incremental_membership") for kwargs in queued), "The save queued no journaled drain."
    queued.run_owners()
    assert _journal_rows(library) == 0, "The drain the save queued left the journal."


def test_live_a_save_that_empties_an_artist_keeps_it_when_another_writer_credits_it_meanwhile(library, monkeypatch):
    """Two writers at once: the save empties the artist while another transaction gives it an album credit. The
    retirement waits for that writer's commit, sees the credit and keeps the artist; neither writer fails. The
    credit is on another album, which the save leaves as it is."""
    import threading

    other = library.entry("Other/Second/01.flac", artist="Other", album="Second")
    library.seed(*library.tracks, {**other, "album_artist": "Other"})
    queued = _hold_background_owners(monkeypatch)
    artist_id = _artist_named(library, "Owner")[0]["id"]
    album = _rows(library, "select id, library_id from library.local_albums where title = 'Second'")[0]
    with isolatedPostgres._connect(library.setup_url) as writer:
        writer.execute("""insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind)
            values (%s, %s, %s, 'featured_member')""", (album["library_id"], album["id"], artist_id))
        outcome = {}
        save = threading.Thread(target=lambda: outcome.update(result=_reattribute(library, "Guest")))
        save.start()
        save.join(timeout=2)
        assert save.is_alive(), "The retirement did not wait for the writer holding the artist."
        writer.commit()
    save.join(timeout=60)

    assert not save.is_alive() and "result" in outcome, "The save did not finish after the other writer committed."
    assert _artist_named(library, "Owner"), "The artist another writer credited meanwhile was retired."
    assert _album_artist(library, ALBUM) == {"Guest"}, "The album did not show its new artist at the commit."
    queued.run_owners()
    assert _journal_rows(library) == 0, "The drain the save queued left the journal."


# (a) A structural tag save while another transaction holds the library-wide marker.

def test_live_a_structural_save_commits_while_another_transaction_holds_a_library_wide_marker(library, monkeypatch):
    queued = _hold_library_wide_marker(library, monkeypatch)

    result = _rename(library, "Renamed Album")

    assert result["track_rows_updated"] == 3
    assert _album_titles(library) == {"Renamed Album"}, "The save's rows did not commit."
    assert _markers(library) == 1, "The save's own transaction drained marker 0."
    _owner_drain_clears_marker(library, queued)


# (b) The same for move-album, confirm-removal and keep-missing.

def test_live_a_move_commits_while_another_transaction_holds_a_library_wide_marker(library, monkeypatch):
    fixture = library
    main = Path(fixture.roots[0]["path"])
    source, destination = main / "Owner" / ALBUM, main / "Owner" / f"{ALBUM} (Moved)"
    shutil.move(str(source), str(destination))
    moved = {}
    for entry in fixture.tracks:
        path = str(destination / Path(entry["path"]).name)
        moved[path] = {**entry, "path": path}
    queued = _hold_library_wide_marker(fixture, monkeypatch)

    persisted = fixture.adapter.persist_moved_album_inventory(
        root_id=fixture.roots[0]["id"], active_file_entries=moved,
        moves=({"source_path": str(source), "destination_path": str(destination),
                "source_root_id": fixture.roots[0]["id"], "destination_root_id": fixture.roots[0]["id"],
                "is_directory": True},),
    )

    assert persisted["inventory_mutation_revision"] > 0
    paths = {row["private_path"] for row in _rows(
        fixture, "select private_path from library.local_track_files where scan_cache_stale is false")}
    assert set(moved) <= paths, "The move's rows did not commit."
    assert _markers(fixture) == 1, "The move's own transaction drained marker 0."
    _owner_drain_clears_marker(fixture, queued)


def _missing_album(fixture):
    """The album's files gone from disk and marked stale, as a scan leaves a missing album."""
    for entry in fixture.tracks:
        Path(entry["path"]).unlink()
    _rows(fixture, """update library.local_track_files
                      set metadata = jsonb_set(metadata, '{scan_cache,stale}', 'true'::jsonb)""")
    return _rows(fixture, "select album_key from library.local_albums where title = %s", (ALBUM,))[0]["album_key"]


def test_live_confirming_a_removal_commits_while_another_transaction_holds_a_library_wide_marker(library, monkeypatch):
    from music_app.services.missing_album_removal_postgres import PostgresMissingAlbumRemovalService

    album_key = _missing_album(library)
    queued = _hold_library_wide_marker(library, monkeypatch)

    result = PostgresMissingAlbumRemovalService(
        library.config, connect=isolatedPostgres._connect, root_health_check=lambda _root: True,
    ).confirm_removal(album_key)

    assert result["removed_album_key"] == album_key
    assert not _rows(library, "select 1 from library.local_albums where album_key = %s", (album_key,))
    assert _markers(library) == 1, "The removal's own transaction drained marker 0."
    _owner_drain_clears_marker(library, queued)


# A guard, not a red: keeping a missing album never reached the publication gate, so it already
# commits at 5ffbaba62. (b)'s reds are the move and the confirmed removal above.
def test_live_keeping_a_missing_album_commits_while_another_transaction_holds_a_library_wide_marker(library, monkeypatch):
    from music_app.services.missing_album_removal_postgres import PostgresMissingAlbumRemovalService

    album_key = _missing_album(library)
    queued = _hold_library_wide_marker(library, monkeypatch)

    PostgresMissingAlbumRemovalService(library.config, connect=isolatedPostgres._connect).keep_missing(album_key)

    assert _markers(library) == 1, "Keeping the album drained marker 0 in its own transaction."
    _owner_drain_clears_marker(library, queued)


# (c) The baseline isn't ready: no full preparation, no wait, and the save commits.

def test_live_a_save_with_the_baseline_not_ready_commits_with_no_full_prepare_and_no_wait(library, monkeypatch):
    from music_app.services import gallery_projection_postgres, scoped_relation_projection

    _hold_background_owners(monkeypatch)
    calls = []
    monkeypatch.setattr(scoped_relation_projection, "tag_edit_baseline_ready", lambda *_a, **_k: False)
    monkeypatch.setattr(gallery_projection_postgres, "ensure_gallery_projection_ready",
                        lambda *_a, **_k: calls.append("full gallery preparation"))
    monkeypatch.setattr(scoped_relation_projection, "ensure_pending_relation_projection_ready",
                        lambda *_a, **_k: calls.append("inline publication"))

    began = time.perf_counter()
    _rename(library, "Saved Anyway")
    elapsed = time.perf_counter() - began

    assert calls == [], f"A user's save ran library-wide preparation: {calls}."
    assert elapsed < 1.0, f"The save waited {elapsed:.2f} s for indexing."
    assert _album_titles(library) == {"Saved Anyway"}


# (d) The save's statements and rows read stay flat at 1, 2,001 and 6,001 albums, with several custom gallery
# scopes published, so the per-header membership patch is counted too (6.5's R4 condition).

def _set_statistics(fixture, analysed):
    """6.5: both statistics states. ``analysed`` gives the inventory tables statistics, as production's have
    after autovacuum. Otherwise autovacuum is off on them (the throwaway test database only) and they must
    have never been analysed, as after a bulk change (case 55)."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        if analysed:
            connection.execute("analyze " + ", ".join(INVENTORY_TABLES))
            return
        for table in INVENTORY_TABLES:
            connection.execute(f"alter table {table} set (autovacuum_enabled = false)")
    _assert_never_analysed(fixture)


def _assert_never_analysed(fixture):
    never = _rows(fixture, """select relname, reltuples from pg_class
        where oid = any(array[%s, %s, %s, %s]::regclass[])""", INVENTORY_TABLES)
    assert all(row["reltuples"] == -1 for row in never), f"The tables were analysed: {never}."


@pytest.mark.parametrize("blank", ["", "   "], ids=["empty", "spaces"])
def test_live_a_blank_album_title_never_reaches_the_same_release_lookup(library, blank, monkeypatch):
    """The same-release lookup names a non-blank title (local_albums_semantic_identity_key's partial condition),
    which matches what it matched before only while the destination title is never blank. A blank album title
    makes the files non-album tracks instead, and no album row takes a blank title."""
    from music_app.services import scan_cache_persistence

    def refuse(**_kwargs):
        raise AssertionError("A blank destination title reached the structural album save.")

    monkeypatch.setattr(scan_cache_persistence, "_persist_structural_album_tag_edit_sql", refuse)
    _hold_background_owners(monkeypatch)
    _rename(library, blank)

    assert ALBUM not in _album_titles(library)
    assert not _rows(library, "select id from library.local_albums where nullif(btrim(title), '') is null")


SIZE_GROWTH_ROWS = 25


@pytest.mark.parametrize("analysed", [False, True], ids=["never-analysed", "analysed"])
def test_live_a_structural_save_reads_and_runs_the_same_at_three_library_sizes_with_custom_scopes(
        library, analysed, monkeypatch):
    """Both statistics states: a save right after a bulk change runs on missing statistics in production
    (case 55), so the save's reads must stay flat without ANALYZE too, by keyed lookups, not by statistics.

    6.5 (11-23): with statistics, 1 -> 2,001 albums may take a one-time planner step; 2,001 -> 6,001 must
    add 25 rows or fewer, which shows that step is not growth."""
    fixture = library
    # The save and then the journal owner's drain it queues are both counted, in that order on this thread.
    _hold_background_owners(monkeypatch)
    adapter, counted = _counting_adapter(fixture)
    # Several custom gallery scopes published, so the per-header membership patch is counted too (R4).
    _publish_custom_scopes(fixture)
    if not analysed:
        _set_statistics(fixture, analysed=False)

    small = _measure_save(fixture, "First Size", adapter, counted)
    _seed_albums(fixture, 2000, analyse=analysed)
    if not analysed:
        _assert_never_analysed(fixture)
    _gallery_state(fixture, "before the 2,001-album save")
    large = _measure_save(fixture, "Second Size", adapter, counted)
    _gallery_state(fixture, "after the 2,001-album save")
    _seed_albums(fixture, 4000, tag="more", analyse=analysed)
    if not analysed:
        _assert_never_analysed(fixture)
    largest = _measure_save(fixture, "Third Size", adapter, counted)

    print("edits always save, (statements, rows read, seconds, per table) at 1, 2,001 and 6,001 albums:",
          small, large, largest)
    assert small[0] == large[0] == largest[0], (
        f"The save's statements grew with the library: {small[0]}, {large[0]}, {largest[0]}.")
    assert largest[1] - large[1] <= SIZE_GROWTH_ROWS, (
        f"The save's rows read grew from 2,001 to 6,001 albums: {large} vs {largest}.")
    if not analysed:
        # Growth is what (d) bounds: reading fewer rows at the larger size (a plan step) is not growth.
        assert large[1] - small[1] <= SIZE_GROWTH_ROWS, (
            f"The save's rows read grew with the library: {small} vs {large}.")


# (e) 6.5: a save reads its album's relation component (every album of the same artist). That is affected-set
# work: it grows with that artist's albums at a small constant per album, never with the library. The
# unrelated library is the same 500 one-artist albums in both measurements.

COMPONENT_ROWS_PER_ALBUM = 25


def test_live_a_save_reads_its_artist_component_at_a_small_constant_per_album(library, monkeypatch):
    fixture = library
    # The save and then the journal owner's drain it queues are both counted, in that order on this thread.
    _hold_background_owners(monkeypatch)
    adapter, counted = _counting_adapter(fixture)
    _seed_albums(fixture, 500, tag="unrelated")
    _seed_albums(fixture, 10, tag="family", own_artist=False)
    small = _measure_save(fixture, "Ten Siblings", adapter, counted)
    _seed_albums(fixture, 490, tag="relatives", own_artist=False)
    large = _measure_save(fixture, "Five Hundred Siblings", adapter, counted)

    per_album = (large[1] - small[1]) / 490
    print("edits always save, component class (statements, rows read, seconds, per table) at N=10 and N=500:",
          small, large, f"rows per added album={per_album:.1f}")
    if large[2] > 1.0:
        print(f"FINDING (not this fix's blocker): a save on an artist with 500 albums took {large[2]:.2f} s.")
    assert small[0] == large[0], f"The save's statements grew with the artist's albums: {small[:2]} vs {large[:2]}."
    assert per_album <= COMPONENT_ROWS_PER_ALBUM, (
        f"The component read costs {per_album:.1f} rows per album: {small} vs {large}.")


def _app_caller():
    """The innermost application frame that issued a statement, as file:line function."""
    import traceback

    for frame in reversed(traceback.extract_stack()[:-2]):
        if "music_app" in frame.filename.replace("\\", "/"):
            return f"{Path(frame.filename).name}:{frame.lineno} {frame.name}"
    return "?"


def _counting_adapter(fixture):
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    class Counting:
        def __init__(self, connection):
            self._connection = connection

        def __getattr__(self, name):
            return getattr(self._connection, name)

        def __enter__(self):
            self._connection.__enter__()
            return self

        def __exit__(self, *exc):
            return self._connection.__exit__(*exc)

        def _inventory_rows_read(self):
            # This transaction's own reads of the inventory tables, visible at once in the same session.
            return self._connection.execute(
                """select coalesce(sum(coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0)), 0)::bigint as n
                   from pg_stat_xact_user_tables
                   where schemaname = 'library' and relname in ('local_albums', 'local_tracks', 'local_track_files', 'local_artists',
                                       'local_album_featured_artists')"""
            ).fetchone()["n"]

        def execute(self, sql, *args, **kwargs):
            statement = " ".join(str(sql).split())
            counted.append(statement[:80])
            try:
                before = self._inventory_rows_read()
            except Exception:
                before = None
            cursor = self._connection.execute(sql, *args, **kwargs)
            if before is not None:
                try:
                    read = self._inventory_rows_read() - before
                except Exception:
                    read = 0
                if read >= 20:
                    counted.heavy.append((read, f"{_app_caller()} | {statement[:200]}"))
            return cursor

    class Counted(list):
        def clear(self):
            super().clear()
            self.heavy = []

    counted = Counted()
    counted.clear()
    adapter = PostgresScanCacheAdapter(fixture.config, connect=lambda url: Counting(isolatedPostgres._connect(url)))
    return adapter, counted


def _measure_save(fixture, title, adapter, counted):
    """(statements, rows read, seconds, rows read per table) for one album rename and the journal owner's
    drain it queues (the gallery shows a non-artist edit when that drain runs), both on counted connections."""
    counted.clear()
    before = _rows_read(fixture)
    began = time.perf_counter()
    _rename(fixture, title, adapter=adapter)
    from music_app.services.scoped_relation_projection import ensure_pending_relation_projection_ready
    ensure_pending_relation_projection_ready(fixture.config, connect=adapter._connect)
    seconds = round(time.perf_counter() - began, 3)
    after = _rows_read(fixture)
    tables = {table: after.get(table, 0) - before.get(table, 0) for table in after}
    for read, statement in sorted(counted.heavy, reverse=True):
        print(f"edits always save, {title!r}: {read} inventory rows read by: {statement}")
    statements = list(counted)
    return len(statements), sum(tables.values()), seconds, {table: rows for table, rows in tables.items() if rows}


INVENTORY_TABLES = ("library.local_artists", "library.local_albums", "library.local_tracks",
                    "library.local_track_files")


CUSTOM_SCOPES = (
    {"gallery_scope": "all", "visible_library_categories": ["main_library"]},
    {"gallery_scope": "all", "visible_library_categories": ["hoard"]},
    {"gallery_scope": "all", "visible_library_categories": ["main_library", "hoard"]},
)


def _publish_custom_scopes(fixture):
    from music_app.services.gallery_projection_postgres import ensure_gallery_projection_ready

    for view_state in CUSTOM_SCOPES:
        ensure_gallery_projection_ready(fixture.config, connect=isolatedPostgres._connect, view_state=view_state)
    headers = _rows(fixture, "select count(distinct scope_key) as n from library.gallery_membership_headers")[0]["n"]
    assert headers >= len(CUSTOM_SCOPES) + 1, "The custom scopes were not published."


def _catalog_columns(connection, table):
    return [row["column_name"] for row in connection.execute(
        """select column_name from information_schema.columns
           where table_schema = 'library' and table_name = %s
             and is_generated = 'NEVER' and is_identity = 'NO' order by ordinal_position""", (table,)).fetchall()]


def _seed_albums(fixture, count, *, tag="bulk", own_artist=True, analyse=True):
    """``count`` one-track albums in one INSERT per table (generate_series): clones of the saved album's
    rows, every column but the identity and generated ones read from the catalog. Each clone has its own
    key, title and folder that share no prefix with the saved album's, so (d) measures the save and not a
    lookup that matches clones by prefix. ``tag`` keeps each batch apart; ``own_artist=False`` keeps the
    saved album's artist (its relation component, which (e) measures) but still its own folder."""
    artist_name = f"'{tag} artist ' || n"
    album_title = f"'{tag} album ' || n"
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        source = connection.execute(
            """select files.id as file_id, tracks.id as track_id, tracks.album_id from library.local_track_files files
               join library.local_tracks tracks on tracks.id = files.track_id where files.private_path = %s""",
            (fixture.tracks[0]["path"],)).fetchone()
        if own_artist:
            clone = {"artist_key": artist_name, "name": artist_name}
            artists = _catalog_columns(connection, "local_artists")
            connection.execute(
                f"""insert into library.local_artists ({", ".join(artists)})
                    select {", ".join(clone.get(column, f"source.{column}") for column in artists)}
                    from library.local_artists source, generate_series(1, %(count)s) n
                    where source.id = (select artist_id from library.local_albums where id = %(album)s)""",
                {"count": count, "album": source["album_id"]})
            album_key = f"{artist_name} || '::' || {album_title}"
        else:
            album_key = f"split_part(source.album_key, '::', 1) || '::' || {album_title}"
        clone = {"album_key": album_key, "title": album_title}
        if own_artist:
            clone["artist_id"] = f"""(select bulk.id from library.local_artists bulk
                where bulk.library_id = source.library_id and bulk.artist_key = {artist_name})"""
            clone["metadata"] = f"""case when source.metadata ? 'album_artist'
                then jsonb_set(source.metadata, '{{album_artist}}', to_jsonb({artist_name}))
                else source.metadata end"""
        albums = _catalog_columns(connection, "local_albums")
        connection.execute(
            f"""insert into library.local_albums ({", ".join(albums)})
                select {", ".join(clone.get(column, f"source.{column}") for column in albums)}
                from library.local_albums source, generate_series(1, %(count)s) n where source.id = %(album)s""",
            {"count": count, "album": source["album_id"]})
        track_key = f"'{tag} track ' || n"
        # Its own song title too: a clone holding the saved song would be a copy of it (copy_folder_links), and
        # a save then rightly reads every copy; that growth is measured on its own in test_copy_folder_links_live.
        clone = {"track_key": track_key, "album_id": "albums.id", "title": f"'{tag} song ' || n",
                 "artist_id": "coalesce(albums.artist_id, source.artist_id)"}
        tracks = _catalog_columns(connection, "local_tracks")
        connection.execute(
            f"""insert into library.local_tracks ({", ".join(tracks)})
                select {", ".join(clone.get(column, f"source.{column}") for column in tracks)}
                from library.local_tracks source cross join generate_series(1, %(count)s) n
                join library.local_albums albums on albums.library_id = source.library_id
                 and albums.title = {album_title}
                where source.id = %(track)s""", {"count": count, "track": source["track_id"]})
        # Its own artist folder and album folder: no folder prefix shared with the saved album.
        folder = f"'{ALBUM}', '{tag} album ' || n"
        if own_artist:
            moved = f"replace(replace({{path}}, {folder}), 'Owner', '{tag} artist ' || n)"
        else:
            moved = f"replace({{path}}, {folder})"
        clone = {"track_id": "tracks.id", "private_path": moved.format(path="source.private_path"),
                 "relative_path": moved.format(path="source.relative_path")}
        files = _catalog_columns(connection, "local_track_files")
        connection.execute(
            f"""insert into library.local_track_files ({", ".join(files)})
                select {", ".join(clone.get(column, f"source.{column}") for column in files)}
                from library.local_track_files source cross join generate_series(1, %(count)s) n
                join library.local_tracks tracks on tracks.library_id = (
                  select library_id from library.local_tracks where id = source.track_id)
                 and tracks.track_key = {track_key}
                where source.id = %(file)s""", {"count": count, "file": source["file_id"]})
    if analyse:
        _vacuum_and_analyse(fixture)
    _finish_live_reconciliation(fixture.config)


def _vacuum_and_analyse(fixture):
    """The inventory tables as production's are after autovacuum: analysed and vacuumed. VACUUM marks the pages
    the seed filled all-visible, so an index-only scan skips their heap. Left to autovacuum (its insert threshold),
    that vacuum lands before or after a measured save at random, and the save's heap reads differ by about 50 rows
    between the two (930 rows read at 2,001 albums after it, 963 at 6,001 before it)."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.autocommit = True  # VACUUM runs outside a transaction.
        connection.execute("vacuum (analyze) " + ", ".join(INVENTORY_TABLES))


# The inventory tables, whose size is the library's, and the albums' featured artists.
INDEX_READ_TABLES = (*(table.removeprefix("library.") for table in INVENTORY_TABLES), "local_album_featured_artists")


def _rows_read(fixture):
    """Rows and index entries read per table so far, once every backend's pending statistics have flushed.

    An idle backend that flushed under a second ago holds its pending statistics for up to 10 s (Postgres's
    PGSTAT_IDLE_INTERVAL), longer than this poll waits. Shared-pool connections (a gallery preparation's lease)
    stay idle, so their reads could land in a later save's window, or a save's own pooled reads after it.
    Closing the pools ends those backends, and a backend flushes its statistics when it exits."""
    from music_app.services import postgres_connections

    postgres_connections.close_pools()
    previous = None
    for _ in range(60):
        with isolatedPostgres._connect(fixture.setup_url) as reader:
            reader.execute("select pg_stat_clear_snapshot()")
            current = {row["relname"]: int(row["read"]) for row in reader.execute(
                """select relname, coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) as read
                   from pg_stat_user_tables where schemaname in ('library', 'app', 'ops')""").fetchall()}
            # Index entries read too: a range walked in an index and filtered before the heap (a bitmap scan
            # on a library_id prefix) reads the library without fetching its rows. Only the inventory's tables:
            # journal and change-log indexes keep dead entries a vacuum removes.
            current.update({f"{row['relname']} (index entries)": int(row["read"]) for row in reader.execute(
                """select relname, coalesce(sum(idx_tup_read), 0)::bigint as read
                   from pg_stat_user_indexes where schemaname = 'library' and relname = any(%s::text[])
                   group by relname""", (list(INDEX_READ_TABLES),)).fetchall()})
        if current == previous:
            return current
        previous = current
        time.sleep(0.25)
    return previous


# R3/R4 (6.5's ruling): headers at different generations. A save shows the edit in every header. A header the
# journal covers (at or after its earliest generation) is patched to the current generation. A header behind
# that floor keeps its generation and the journal stays for its owner. The owner's drain then realigns every
# header and empties the journal.

def _headers(fixture):
    return {row["scope_key"]: row["source_generation"] for row in _rows(
        fixture, "select scope_key, source_generation from library.gallery_membership_headers")}


def _generation(fixture):
    return _rows(fixture, "select generation from library.gallery_projection_state")[0]["generation"]


def _gallery_state(fixture, label):
    """Printed when a header test fails: header generations, the current generation, the journal and each
    scope's albums, so a skipped patch is located from one run."""
    print(f"edits always save, gallery state {label}:",
          "current", _generation(fixture), "headers", _headers(fixture),
          "journal", [(row["album_id"], row["first_gallery_generation"]) for row in _rows(fixture,
              "select album_id, first_gallery_generation from library.local_relation_dirty_albums order by 1")],
          "albums", [(row["id"], row["album_key"], row["title"]) for row in _rows(fixture,
              "select id, album_key, title from library.local_albums order by id limit 5")],
          "entries", sorted((row["scope_key"][:8], row["album_key"]) for row in _rows(fixture,
              "select scope_key, album_key from library.gallery_membership_entries order by 1, 2 limit 20")))


def _scopes_showing(fixture, title, *, connection=None):
    return {row["scope_key"] for row in _rows(fixture, """
        select distinct entries.scope_key from library.gallery_membership_entries entries
        join library.local_albums albums on albums.album_key = entries.album_key
        where albums.title = %s""", (title,), connection=connection)}


@pytest.mark.parametrize("analysed", [False, True], ids=["never-analysed", "analysed"])
def test_live_a_saved_edit_reaches_every_scope_through_its_queued_drain(library, analysed):
    """R4 (orchestrator, 11-23): the client shows the edit at the Save click; the server's gallery follows
    when the drain the save queues runs. A reload or another tab sees the old value until then, so the gap
    from the save's commit to the edit in every scope holding the album, with the journal empty, is
    measured and reported, in both statistics states (6.5)."""
    _set_statistics(library, analysed)
    _publish_custom_scopes(library)
    holding = _scopes_showing(library, ALBUM)
    assert holding, "The album is in no gallery scope before the save."

    _rename(library, "Reached By The Drain")
    gap = _seconds_until_shown(library, holding, "Reached By The Drain")
    print(f"edits always save, R4 gap from the save's commit to the edit in every scope: {gap * 1000:.0f} ms")

    assert holding <= _scopes_showing(library, "Reached By The Drain"), (
        f"The drain the save queued did not publish the edit within {gap:.1f} s.")
    assert _journal_rows(library) == 0, "The drain the save queued left the journal."
    # A reload or another tab sees the old value for this long (the saving screen updates at the click).
    assert gap < R4_GAP_BOUND, f"The save-to-gallery gap regressed: {gap * 1000:.0f} ms."


R4_GAP_BOUND = 1.0


def _seconds_until_shown(fixture, scopes, title, *, timeout=10):
    """Seconds from now until every one of ``scopes`` shows the album titled ``title`` and the journal is
    empty (or the timeout), polled over the fixture's one connection."""
    connection = fixture.poll_connection
    began = time.perf_counter()
    while not (scopes <= _scopes_showing(fixture, title, connection=connection)
               and _journal_rows(fixture, connection=connection) == 0) and (
            time.perf_counter() - began < timeout):
        time.sleep(0.005)
    return time.perf_counter() - began


def _journal_rows(fixture, *, connection=None):
    return _rows(fixture, "select count(*) as n from library.local_relation_dirty_albums",
                 connection=connection)[0]["n"]


def _lower_one_header(fixture):
    from music_app.services import library_browse_postgres as browse
    from music_app.services.gallery_projection_postgres import gallery_projection_scope_key

    _publish_custom_scopes(fixture)
    # The root scope, named: a scope key hashes the builder version, so the first key in order may be a scope
    # that holds none of the fixture's albums (New Arrivals).
    behind = gallery_projection_scope_key(browse._root_sidebar_view_state({}))
    assert behind in _scopes_showing(fixture, ALBUM), "The root header does not hold the album before the save."
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""update library.gallery_membership_headers set source_generation = source_generation - 1
            where scope_key = %s""", (behind,))
    return behind


@pytest.mark.parametrize("analysed", [False, True], ids=["never-analysed", "analysed"])
def test_live_a_save_shows_in_every_header_the_journal_covers(library, analysed):
    """Rewritten for R4 (orchestrator, 11-23): the save, then the drain it queues. With one header behind the
    journal, the edit still reaches every scope that held the album, within the R4 bound."""
    _set_statistics(library, analysed)
    behind = _lower_one_header(library)
    holding = _scopes_showing(library, ALBUM) - {behind}
    assert holding, "No header the journal covers holds the album."

    _rename(library, "Shown Everywhere")
    gap = _seconds_until_shown(library, holding, "Shown Everywhere")

    assert holding <= _scopes_showing(library, "Shown Everywhere"), (
        "The edit is missing from a header the journal covers after the save's drain.")
    assert _journal_rows(library) == 0, "The drain the save queued left the journal."
    assert gap < R4_GAP_BOUND, f"The covered headers showed the edit after {gap * 1000:.0f} ms."


@pytest.mark.parametrize("analysed", [False, True], ids=["never-analysed", "analysed"])
def test_live_a_save_shows_in_a_header_behind_the_journal_after_its_drain(library, analysed):
    """Rewritten for R4: a header behind the journal (a restored database) is realigned by the drain the save
    queues, and then shows the edit at the current generation, within the R4 bound."""
    _set_statistics(library, analysed)
    behind = _lower_one_header(library)
    assert behind in _scopes_showing(library, ALBUM), "The lowered header does not hold the album."

    _rename(library, "Shown Behind Too")
    gap = _seconds_until_shown(library, {behind}, "Shown Behind Too")

    assert behind in _scopes_showing(library, "Shown Behind Too"), (
        "The edit never reached the header behind the journal.")
    assert _headers(library)[behind] == _generation(library), "The drain left the header behind."
    assert _journal_rows(library) == 0, "The drain the save queued left the journal."
    assert gap < R4_GAP_BOUND, f"The header behind the journal showed the edit after {gap * 1000:.0f} ms."


def test_live_the_owners_drain_catches_every_header_up_and_empties_the_journal(library, monkeypatch):
    queued = _hold_background_owners(monkeypatch)
    _publish_custom_scopes(library)
    with isolatedPostgres._connect(library.setup_url) as connection:
        connection.execute("update library.gallery_membership_headers set source_generation = source_generation - 1")
    _rename(library, "Realigned By The Owner")
    assert _rows(library, "select count(*) as n from library.local_relation_dirty_albums where album_id > 0")[0]["n"] >= 1, (
        "The save emptied the journal ahead of the headers (R3).")

    showing_before = _scopes_showing(library, "Realigned By The Owner")
    # The journal owner's drain the save queued, as queue_journaled_relation_drain schedules it.
    assert any(kwargs.get("incremental_membership") for kwargs in queued), "The save queued no journaled drain."
    queued.run_owners()
    # A header behind the change log's coverage catches up in the background, batch by batch (0344).
    from music_app.services import gallery_membership_catch_up

    gallery_membership_catch_up.wait_for_background_work()

    current = _generation(library)
    assert set(_headers(library).values()) == {current}, f"A header stayed behind after the owner's drain: {_headers(library)}."
    assert _rows(library, "select count(*) as n from library.local_relation_dirty_albums")[0]["n"] == 0
    assert showing_before <= _scopes_showing(library, "Realigned By The Owner")
    assert _scopes_showing(library, "Realigned By The Owner"), "The owner's drain did not publish the edit."


# 6.5's conditions on R1 and R5.

# A guard, not a red: the journaled drain was already single-flight at 5ffbaba62. It holds R1's
# deferral to that one owner. The writes queued during a failed drain coalesce into one follow-up, which runs
# even though the drain before it failed (PR #159 review H4); a failure itself never schedules another.
def test_repeated_publication_failures_make_no_back_to_back_drains(library, monkeypatch):
    import threading

    from music_app.services import gallery_projection_postgres, scoped_relation_projection
    from music_app.services.cache import _CACHE_WRITE_EXECUTOR

    drains, release = [], threading.Event()

    def failing(*_args, **_kwargs):
        drains.append(time.monotonic())
        release.wait(2)
        raise RuntimeError("publication failed")

    monkeypatch.setattr(scoped_relation_projection, "ensure_pending_relation_projection_ready", failing)
    for _ in range(5):
        gallery_projection_postgres.queue_journaled_relation_drain(library.config)
    release.set()
    for _ in range(3):
        _CACHE_WRITE_EXECUTOR.submit(lambda: None).result(timeout=30)
    time.sleep(0.5)

    assert len(drains) == 2, f"Expected the failed drain and one coalesced follow-up: {len(drains)} drains."


# A guard, not a red: no ordinary event started the one-time build at 5ffbaba62 (R5).
def test_live_no_save_request_or_watcher_event_starts_the_one_time_build(library, monkeypatch):
    from music_app.services import gallery_projection_postgres, relation_projection_postgres
    from music_app.services.cache import _CACHE_WRITE_EXECUTOR
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from tests.py.test_problematic_albums import _watcher_pass

    started = []
    monkeypatch.setattr(relation_projection_postgres, "ensure_relation_projection_ready",
                        lambda *_a, **_k: started.append("relation build") or {"ready": True})
    monkeypatch.setattr(gallery_projection_postgres, "initialize_gallery_membership",
                        lambda *_a, **_k: started.append("gallery build"))

    _rename(library, "Saved Once")
    from music_app.services.library_browse_postgres import GalleryProjectionPending
    try:  # An ordinary read: the root's tree, from the published gallery or pending.
        PostgresLibraryBrowseRepository(library.config).build_root_sidebar_payload(query_params={})
    except GalleryProjectionPending:
        pass
    _watcher_pass(library, active=[{**library.tracks[0], "title": "Watcher Title"}])
    for _ in range(3):
        _CACHE_WRITE_EXECUTOR.submit(lambda: None).result(timeout=60)

    assert started == [], f"An ordinary event started the one-time build: {started}."


# A guard, not a red: a structural save already committed when its publication raised at
# 5ffbaba62. It holds R1's savepoint to the same outcome.
# Paired with the owner's next drain publishing the deferred edit (6.5).
def test_live_a_rolled_back_publication_leaves_the_edit_committed(library, monkeypatch):
    from music_app.services import scoped_relation_projection

    def failing(*_args, **_kwargs):
        raise RuntimeError("Library changes are still being reconciled.")

    publish = scoped_relation_projection.publish_affected_relation_projection
    monkeypatch.setattr(scoped_relation_projection, "publish_affected_relation_projection", failing)

    _rename(library, "Committed Despite Publication")

    assert _album_titles(library) == {"Committed Despite Publication"}, "The publication's failure lost the edit."
    journaled = _rows(library, "select count(*) as n from library.local_relation_dirty_albums where album_id > 0")[0]["n"]
    assert journaled >= 1, "The edit's albums were not left in the journal for their owner."

    # Deferred never means never: the journal owner's next drain publishes the edit with no other action.
    from music_app.services.cache import _CACHE_WRITE_EXECUTOR
    from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain

    monkeypatch.setattr(scoped_relation_projection, "publish_affected_relation_projection", publish)
    queue_journaled_relation_drain(library.config)
    for _ in range(3):
        _CACHE_WRITE_EXECUTOR.submit(lambda: None).result(timeout=60)
    left = _rows(library, "select count(*) as n from library.local_relation_dirty_albums where album_id > 0")[0]["n"]
    assert left == 0, f"The owner's drain left {left} journaled album(s) unpublished."
    shown = _rows(library, """select count(*) as n from library.gallery_membership_entries entries
        join library.local_albums albums on albums.album_key = entries.album_key
        where albums.title = 'Committed Despite Publication'""")[0]["n"]
    assert shown >= 1, "The owner's drain did not publish the saved album to the gallery."


# 6.5 (11-23): a save patches every gallery header in the same five statements at any header count; a header
# whose patch the database refuses is left to the drain while the others are patched.

def _all_header_view_states():
    """Every distinct gallery header the app can publish: the default scope with each non-empty set of
    library categories, and New Arrivals."""
    from itertools import combinations

    categories = ["main_library", "hoard", "new_arrivals"]
    subsets = [list(combo) for size in (1, 2, 3) for combo in combinations(categories, size)]
    return ([{"gallery_scope": "all", "visible_library_categories": subset} for subset in subsets]
            + [{"gallery_scope": "new_arrivals", "visible_library_categories": ["new_arrivals"]}])


def _publish_headers(fixture, view_states):
    from music_app.services.gallery_projection_postgres import ensure_gallery_projection_ready

    for view_state in view_states:
        ensure_gallery_projection_ready(fixture.config, connect=isolatedPostgres._connect, view_state=view_state)
    return _rows(fixture, "select count(*) as n from library.gallery_membership_headers")[0]["n"]


def _keep_only_headers(fixture, view_states):
    """Startup publishes every header (6e6b25199), so a library with fewer published headers is made by
    removing the others; their membership rows go with them (on delete cascade)."""
    from music_app.services.gallery_projection_postgres import gallery_projection_scope_key

    _rows(fixture, "delete from library.gallery_membership_headers where scope_key <> all(%s::text[])",
          ([gallery_projection_scope_key(view_state) for view_state in view_states],))
    return _rows(fixture, "select count(*) as n from library.gallery_membership_headers")[0]["n"]


def _rows_written(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as reader:
        reader.execute("select pg_stat_clear_snapshot()")
        return int(reader.execute(
            """select coalesce(sum(n_tup_ins + n_tup_upd + n_tup_del), 0) as n
               from pg_stat_user_tables where schemaname = 'library'""").fetchone()["n"])


HEADER_ROWS_PER_ALBUM = 60


def test_live_a_save_patches_every_gallery_header_in_the_same_statements_at_two_and_eight_headers(
        library, monkeypatch):
    fixture = library
    _hold_background_owners(monkeypatch)
    adapter, counted = _counting_adapter(fixture)
    view_states = _all_header_view_states()
    _publish_headers(fixture, view_states[:2])
    few = _keep_only_headers(fixture, view_states[:2])
    written_before = _rows_written(fixture)
    small = _measure_save(fixture, "Two Headers", adapter, counted)
    small_written = _rows_written(fixture) - written_before
    many = _publish_headers(fixture, view_states)
    written_before = _rows_written(fixture)
    large = _measure_save(fixture, "Eight Headers", adapter, counted)
    large_written = _rows_written(fixture) - written_before

    print(f"edits always save, header batch: {few} headers {small[:3]} written={small_written}; "
          f"{many} headers {large[:3]} written={large_written}")
    assert few < many, "The second measurement did not add headers."
    assert small[0] == large[0], f"The save's statements grew with the headers: {small[:2]} vs {large[:2]}."
    added = many - few
    # One edited album: reads and writes may grow only with headers x edited albums.
    assert large[1] - small[1] <= HEADER_ROWS_PER_ALBUM * added, (
        f"Rows read grew more than {HEADER_ROWS_PER_ALBUM} per added header: {small} vs {large}.")
    assert large_written - small_written <= HEADER_ROWS_PER_ALBUM * added, (
        f"Rows written grew more than {HEADER_ROWS_PER_ALBUM} per added header: {small_written} vs {large_written}.")


def test_live_a_header_whose_patch_is_refused_is_left_to_the_drain_while_the_others_are_patched(
        library, monkeypatch):
    from music_app.services import gallery_projection_postgres as gallery
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = library
    _hold_background_owners(monkeypatch)
    _publish_headers(fixture, _all_header_view_states()[:4])
    holding_keys = _scopes_showing(fixture, ALBUM)
    old_key = _rows(fixture, "select album_key from library.local_albums where title = %s", (ALBUM,))[0]["album_key"]
    _rename(fixture, "Patched Except One")
    album = _rows(fixture, "select id, album_key from library.local_albums where title = %s",
                  ("Patched Except One",))[0]

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        context = gallery.gallery_projection_context(connection)
        headers = gallery._membership_headers(connection, {**context, "builder_version": gallery.BUILDER_VERSION})
        holding = [header for header in headers if header["scope_key"] in holding_keys]
        assert len(holding) >= 2, "Too few headers hold the album to compare."
        behind = holding[0]["scope_key"]
        aliases = PostgresLibraryBrowseRepository(fixture.config)._load_relation_alias_maps(
            connection=connection)["alias_to_canonical"]
        publish_all = gallery._header_membership_publisher(
            # The publication's affected keys: the album's key before and after the edit, as the journal has them.
            connection, fixture.config, context, sorted({old_key, album["album_key"]}), [album["id"]], aliases)
        # One header's expected generation is behind its stored one, as if it changed meanwhile.
        refused = publish_all([
            (header, header["source_generation"] - 1 if header["scope_key"] == behind else header["source_generation"])
            for header in holding])
        connection.commit()

    assert refused == [behind], f"Only the header behind should be refused: {refused}."
    showing = _scopes_showing(fixture, "Patched Except One")
    assert {header["scope_key"] for header in holding} - {behind} <= showing, (
        "A refusal of one header stopped the others from being patched.")
    assert behind not in showing, "The refused header was patched anyway."


# Search during a scan (owner approved 11-25): a targeted publication (a scan batch or a watcher pass) reads the
# membership context of the albums it touches. As ``id in (<candidates>)`` the planner pulled the candidates up
# into a join and, misjudging them (16,830 estimated, 231 found on the production-calibration library),
# hash-joined them against a parallel sequential scan of every track file: 8-12 s per batch while searches
# waited. The plan's shape, not its timing, is the contract: the candidate ids are resolved once, and the
# track files are read with them directly, never joined against the candidate scans.


def _plan_nodes(node, *, init_plan=False):
    """(node, under an InitPlan) for every node of an EXPLAIN (FORMAT JSON) plan tree."""
    init_plan = init_plan or node.get("Parent Relationship") == "InitPlan"
    yield node, init_plan
    for child in node.get("Plans", ()):
        yield from _plan_nodes(child, init_plan=init_plan)


def test_live_a_targeted_publication_reads_its_membership_context_by_key(library):
    from music_app.services.album_local_membership import physical_album_root
    from music_app.services.scan_cache_persistence import _SOURCE, _targeted_membership_context_sql

    fixture = library
    entry = fixture.tracks[0]
    identity = "\x1f".join(
        " ".join(str(value).lower().split()) for value in (entry.get("album_artist") or entry["artist"], entry["album"]))
    params = {
        "source": _SOURCE, "album_identities": [identity],
        "identity_artists": [identity.split("\x1f")[0]], "identity_albums": [identity.split("\x1f")[1]],
        "physical_roots": [physical_album_root(entry["path"]).replace("\\", "/")],
    }
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        with connection.transaction():
            # Three files are always cheapest to read whole; the shape is what scales with the library.
            connection.execute("set local enable_seqscan = off")
            plan = connection.execute(
                "explain (format json) " + _targeted_membership_context_sql(), params,
            ).fetchone()
    root = (plan["QUERY PLAN"] if isinstance(plan, dict) else plan[0])[0]["Plan"]
    nodes = list(_plan_nodes(root))

    candidate_scans = [(node, init) for node, init in nodes if str(node.get("Alias", "")).startswith("candidate")]
    assert candidate_scans and all(init for _node, init in candidate_scans), (
        "The candidate ids are joined into the main query instead of resolved once as an InitPlan.")
    outer = [node for node, init in nodes if not init and node.get("Alias") == "local_track_files"]
    assert outer, "The main query never reads library.local_track_files."
    # The outer read applies the resolved ids itself: by primary key at production size (231 rows of 160k);
    # on three files the planner may pick any index and filter, which is still a lookup, never a join.
    for node in outer:
        conditions = " ".join(
            str(lookup.get(key, "")) for lookup in (node, *node.get("Plans", ())) for key in ("Index Cond", "Filter"))
        assert re.search(r"(?<![\w.])(?:local_track_files\.)?id = ANY \(\(InitPlan \d+\)", conditions), (
            "The track files are not read with the resolved candidate ids: " + str({
                key: node.get(key) for key in ("Node Type", "Index Name", "Index Cond", "Filter")}))
