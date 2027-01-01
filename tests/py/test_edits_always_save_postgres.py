"""Edits always save (owner, 2026-11-22: "Any edits user makes should be saved despite any background indexing
or rescanning").

A user's write commits its own rows and hands its albums to the relation owner. It is never refused because
another transaction holds a library-wide marker or the baseline isn't ready, never waits for or runs a full
gallery preparation, and never drains a marker it doesn't own (6.5's four reds, a-d).
"""
from __future__ import annotations

import contextlib
import re
import shutil
import time
from functools import partial
from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _finish_live_reconciliation, watcher_repair_inventory,
)

ALBUM = "Saved Album"


@pytest.fixture
def library(watcher_repair_inventory):
    yield from _library(watcher_repair_inventory, numbered=False)


@pytest.fixture
def numbered_library(watcher_repair_inventory):
    """``library`` with its tracks numbered 1, 2 and 3, so a blank-Album track has numbered neighbours and keeps
    its album (infer_blank_album_membership); ``library``'s tracks all carry the entry default, 1."""
    yield from _library(watcher_repair_inventory, numbered=True)


@pytest.fixture
def no_autovacuum(watcher_repair_inventory):
    with _autovacuum_off(watcher_repair_inventory):
        yield


@contextlib.contextmanager
def _autovacuum_off(fixture):
    """Autovacuum is off on every table a measured save reads, in every statistics state, so it cannot act between
    a seed and a save: the setting is each table's own, in the isolated test database only, and is put back after
    the test, passed or failed.

    Two effects changed the rows read by more than the library's size did. A vacuum that empties the change
    journal's pages makes the same lookups read that table whole (8 rows more). A session holding an old snapshot
    while the seed is vacuumed, as an autovacuum worker can, added 53 rows between 2,001 and 6,001 albums."""
    tables = [row["name"] for row in _rows(fixture, """
        select format('%%I.%%I', schemaname, relname) as name
        from pg_stat_user_tables where schemaname in ('library', 'app', 'ops')""")]

    def switch(setting):
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            for table in tables:
                connection.execute(f"alter table {table} {setting}")

    switch("set (autovacuum_enabled = false)")
    try:
        yield
    finally:
        switch("reset (autovacuum_enabled)")


def test_live_an_edited_track_loads_its_folder_and_disc_subfolders_only(watcher_repair_inventory):
    """The sibling load of an edit: the edited file's own folder and that folder's disc subfolders, nothing
    else. The folder name carries characters special to a pattern, a neighbour shares its name as a prefix,
    and the other root holds the same relative folder."""
    fixture = watcher_repair_inventory
    folder = "Owner/Rain [Live] (a+b)"
    inside = [f"{folder}/01.flac", f"{folder}/02.flac", f"{folder}/CD 2/01.flac", f"{folder}/disc-3/01.flac"]
    outside = [f"{folder}/Scans/01.flac", f"{folder}/CD 2/Deep/01.flac", f"{folder} Extra/01.flac",
               f"{folder}0/01.flac", "Owner/Rain L (aab)/01.flac", "Owner/Other/CD 2/01.flac"]
    entries = {relative: fixture.entry(relative, album="Rain") for relative in inside + outside}
    other_root = fixture.entry(f"{folder}/01.flac", root=1, album="Rain")
    fixture.seed(*entries.values(), other_root)

    loaded = fixture.adapter.load_file_entries({entries[inside[0]]["path"]}, include_siblings=True)

    assert set(loaded) == {entries[relative]["path"] for relative in inside}
    from_disc = fixture.adapter.load_file_entries({entries[inside[2]]["path"]}, include_siblings=True)
    assert set(from_disc) == set(loaded)


def _library(watcher_repair_inventory, *, numbered):
    """The save leases from the app's connection pool, as production's adapter does, so the drain it queues
    inherits pooled connections, not a fresh connection per call. R4 polls over one connection opened here,
    before any save, so neither a connection opened after the commit nor one per poll counts as gap
    (12-08: on a loaded Windows machine fresh opens took 100-220 ms each and made most of the R4 gap)."""
    from music_app.services import postgres_connections
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    fixture = watcher_repair_inventory
    fixture.adapter = PostgresScanCacheAdapter(fixture.config)
    fixture.tracks = [fixture.entry(f"Owner/{ALBUM}/{number:02}.flac", album=ALBUM) for number in (1, 2, 3)]
    if numbered:
        for number, track in enumerate(fixture.tracks, start=1):
            track["track_number"] = number
    fixture.seed(*fixture.tracks)
    with isolatedPostgres._connect(fixture.setup_url) as poll_connection:
        poll_connection.autocommit = True
        fixture.poll_connection = poll_connection
        yield fixture
    # A queued drain may still hold a lease: the next test's baseline reset must find no pooled backend.
    isolatedPostgres.quiesce_background_executors()
    postgres_connections.close_pools()


@contextlib.contextmanager
def _new_library(fixture, *, numbered=False):
    """``library`` (or ``numbered_library``) once more in the same test: the database as migrated, the same roots,
    autovacuum off (a reset may build the tables anew, without that setting)."""
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore

    isolatedPostgres.reset_to_prepared_baseline(fixture.setup_url, fixture.runtime_url)
    PostgresLibraryRootSettingsStore(fixture.config).save_settings({
        "main_library_roots": [fixture.roots[0]], "hoarding_library_roots": [fixture.roots[1]],
        "new_arrivals_roots": []})
    with _autovacuum_off(fixture):
        yield from _library(fixture, numbered=numbered)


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


def _joint_artist(fixture, guest, *, adapter=None):
    """A structural artist edit of the album's first track to a joint credit led by its own artist."""
    adapter = adapter or fixture.adapter
    track = fixture.tracks[0]
    previous = {track["path"]: dict(track)}
    updated = {track["path"]: {**track, "artist": f"Owner feat. {guest}"}}
    options = dict(changed_paths=set(previous), previous_file_entries=previous, updated_file_entries=updated,
                   changed_field_names={"artist"})
    adapter.validate_structural_tag_edit(**options)
    result = adapter.persist_structural_tag_edit(**options)
    fixture.tracks = [updated[track["path"]], *fixture.tracks[1:]]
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


# (d) The save's statements and rows read stay flat at 2,001, 4,001 and 6,001 albums, with several custom gallery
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
# Without statistics PostgreSQL reads a small table whole and takes an index once the table has grown: up to about
# 1,000 albums a save reads thousands of rows more than at 2,001. Every library starts past that step.
SETTLED_ALBUMS = 2000


def _saves_at_three_sizes(fixture, monkeypatch, saves, *, analysed, numbered=False):
    """``saves`` measured in a new library that grows from 2,001 to 4,001 and 6,001 albums between them
    and, without statistics, in another new one that stays at 2,001 but takes the same steps."""
    measured = []
    for grows in (True, False)[:1 if analysed else 2]:
        with monkeypatch.context() as held, _new_library(fixture, numbered=numbered) as library:
            # The save and then the journal owner's drain it queues are both counted, in that order on this thread.
            _hold_background_owners(held)

            def grow(count, tag="bulk"):
                _seed_albums(library, count if grows else 0, tag=tag, analyse=analysed)

            _seed_albums(library, SETTLED_ALBUMS, tag="settled", analyse=analysed)
            measured.append(saves(library, grow))
    return measured


def _assert_reads_do_not_grow_with_the_library(name, grown, unchanged=None):
    """Three saves of one album, at 2,001, 4,001 and 6,001 albums (``grown``), beside the same saves in a library
    that stayed at 2,001 (``unchanged``).

    A save meets the old row versions and the artists the saves before it left behind, so a later save reads more in
    a library of any size. The size's own part is what a save reads beyond the same-numbered save in the library
    that got no albums: a step that comes once is held to SIZE_GROWTH_ROWS there. That it is no growth is what the
    second bound holds: from 4,001 to 6,001 albums the reads stay flat.

    With statistics only the second bound applies."""
    print(f"{name}, (statements, rows read, seconds, per table) at 2,001, 4,001 and 6,001 albums:", *grown)
    small, large, largest = grown
    assert small[0] == large[0] == largest[0], (
        f"The save's statements grew with the library: {small[0]}, {large[0]}, {largest[0]}.")
    assert largest[1] - large[1] <= SIZE_GROWTH_ROWS, (
        f"The save's rows read grew from 4,001 to 6,001 albums: {large} vs {largest}.")
    if unchanged is None:
        return
    print(f"{name}, the same saves with no albums added:", *unchanged)
    for number, (same, more) in enumerate(zip(unchanged, grown), start=1):
        assert more[0] == same[0], (
            f"Save {number} runs other statements in a larger library: {same[0]} vs {more[0]}.")
        assert more[1] - same[1] <= SIZE_GROWTH_ROWS, (
            f"Save {number} reads more rows in a larger library: {same} vs {more}.")


def _album_changes(library, grow, *, analysed, besides=None):
    adapter, counted = _counting_adapter(library, besides=besides)
    # Several custom gallery scopes published, so the per-header membership patch is counted too (R4).
    _publish_custom_scopes(library)
    if not analysed:
        _set_statistics(library, analysed=False)

    small = _measure_save(library, "First Size", adapter, counted)
    grow(2000)
    if not analysed:
        _assert_never_analysed(library)
    _gallery_state(library, "before the 4,001-album save")
    large = _measure_save(library, "Second Size", adapter, counted)
    _gallery_state(library, "after the 4,001-album save")
    grow(2000, tag="more")
    if not analysed:
        _assert_never_analysed(library)
    return small, large, _measure_save(library, "Third Size", adapter, counted)


def _joint_artist_changes(library, grow, *, analysed, besides=None):
    adapter, counted = _counting_adapter(library, besides=besides)
    if not analysed:
        _set_statistics(library, analysed=False)

    small = _measure_save(library, "Wick Guest", adapter, counted, edit=_joint_artist)
    grow(2000)
    large = _measure_save(library, "Ember Guest", adapter, counted, edit=_joint_artist)
    grow(2000, tag="more")
    return small, large, _measure_save(library, "Lamp Guest", adapter, counted, edit=_joint_artist)


def _blank_album_joint_artist_changes(library, grow, *, analysed, besides=None):
    adapter, counted = _counting_adapter(library, besides=besides)
    if not analysed:
        _set_statistics(library, analysed=False)

    small = _measure_save(library, "Wick Guest", adapter, counted, edit=_blank_album_joint_artist)
    _assert_blank_album_track_saved(library, "Wick Guest")
    _restore_blank_album_track(library)
    grow(2000)
    large = _measure_save(library, "Ember Guest", adapter, counted, edit=_blank_album_joint_artist)
    _assert_blank_album_track_saved(library, "Ember Guest")
    _restore_blank_album_track(library)
    grow(2000, tag="more")
    largest = _measure_save(library, "Lamp Guest", adapter, counted, edit=_blank_album_joint_artist)
    _assert_blank_album_track_saved(library, "Lamp Guest")
    return small, large, largest


@pytest.mark.parametrize("analysed", [False, True], ids=["never-analysed", "analysed"])
def test_live_a_structural_save_reads_and_runs_the_same_at_three_library_sizes_with_custom_scopes(
        watcher_repair_inventory, analysed, monkeypatch):
    """Both statistics states: a save right after a bulk change runs on missing statistics in production
    (case 55), so the save's reads must stay flat without ANALYZE too, by keyed lookups, not by statistics."""
    _assert_reads_do_not_grow_with_the_library("edits always save", *_saves_at_three_sizes(
        watcher_repair_inventory, monkeypatch, partial(_album_changes, analysed=analysed), analysed=analysed))


# What an album change writes, by name: the check below vacuums these itself, so no autovacuum decides its result.
TABLES_AN_ALBUM_CHANGE_WRITES = tuple(f"library.{name}" for name in (
    "local_artists", "local_albums", "local_tracks", "local_track_files", "local_album_featured_artists", "libraries",
    "local_relation_album_facts", "local_relation_projection_entries", "local_relation_projection_state",
    "local_relation_compatibility_entries", "local_relation_compatibility_state", "local_relation_dirty_albums",
    "gallery_membership_headers", "gallery_membership_entries", "gallery_membership_artists",
    "gallery_membership_change_log", "gallery_membership_change_log_state", "gallery_artist_tree_blocks",
    "gallery_artist_tree_upper_blocks", "gallery_projection_state", "gallery_header_generations",
    "problematic_index_dirty_albums"))


def _vacuum_what_an_album_change_writes(library):
    from music_app.services import postgres_connections

    postgres_connections.close_pools()
    with isolatedPostgres._connect(library.setup_url) as connection:
        connection.autocommit = True  # VACUUM runs outside a transaction.
        connection.execute("vacuum " + ", ".join(TABLES_AN_ALBUM_CHANGE_WRITES))


def _album_change_after_a_vacuum(library, monkeypatch, *, besides=None, after_each=None):
    """The 4th and the 36th change of one album, each the first after a vacuum. Only these two are measured: a
    measured save waits over a second for the server's statistics."""
    from music_app.services.scoped_relation_projection import ensure_pending_relation_projection_ready

    _hold_background_owners(monkeypatch)
    adapter, counted = _counting_adapter(library, besides=besides)
    _publish_custom_scopes(library)
    _set_statistics(library, analysed=False)
    measured = []
    for number in range(1, 37):
        if number in (4, 36):
            _vacuum_what_an_album_change_writes(library)
            measured.append(_measure_save(library, f"Title {number:02}", adapter, counted))
        else:
            _rename(library, f"Title {number:02}")
            ensure_pending_relation_projection_ready(library.config, connect=isolatedPostgres._connect)
        if after_each:
            after_each(library, number)
    return measured


def _assert_nothing_outlives_the_vacuum(early, late):
    assert early[0] == late[0], f"A later save of the album runs other statements: {early[0]} vs {late[0]}."
    assert late[1] - early[1] <= SIZE_GROWTH_ROWS, (
        f"The save's rows read grew over 35 saves, and a vacuum did not undo it: {early} vs {late}.")


def test_live_35_changes_of_one_album_leave_nothing_a_vacuum_does_not_remove(
        no_autovacuum, library, monkeypatch):
    """A save reads the index entries of the row versions earlier saves of its album left, about 7 rows more each
    time: without a vacuum 829 rows at the first save, 870 at the third, 987 at the twentieth. That is known and
    harmless: those twenty saves took 180 to 191 ms each, the last no longer than the first, and a vacuum removes those
    entries. Growth that outlives the vacuum is what this holds: two saves are compared, each the first after one.

    Open: a joint artist or blank album save with a new guest each time also reads more after a vacuum, and these
    two saves with two guests in turn read more after it than before. No check covers them yet."""
    _assert_nothing_outlives_the_vacuum(*_album_change_after_a_vacuum(library, monkeypatch))


def test_live_a_row_left_behind_by_each_save_fails_the_vacuum_check(no_autovacuum, library, monkeypatch):
    """The check's own proof: one row a save that no vacuum removes, read by every later save. The 36th save reads 32
    of them more than the 4th; twenty saves would leave 17, within the limit."""
    def leave_a_row(library, number):
        _rows(library, "insert into library.left_behind values (%s)", (number,))

    def read_them(_library):
        return "select n from library.left_behind", ()

    # A table of its own: no trigger, and nothing of the save reads it.
    _rows(library, "create table library.left_behind (n integer)")
    try:
        _rows(library, "grant select on library.left_behind to public")
        early, late = _album_change_after_a_vacuum(library, monkeypatch, besides=read_them, after_each=leave_a_row)
    finally:
        _rows(library, "drop table library.left_behind")
    with pytest.raises(AssertionError, match="a vacuum did not undo it"):
        _assert_nothing_outlives_the_vacuum(early, late)


@pytest.mark.parametrize(("saves", "numbered"), [
    (_album_changes, False), (_joint_artist_changes, False), (_blank_album_joint_artist_changes, True),
], ids=["album", "joint-artist", "blank-album"])
def test_live_a_save_that_reads_one_album_in_fifty_fails_the_size_check(
        watcher_repair_inventory, saves, numbered, monkeypatch):
    """The size checks' own proof: 40 more rows by key with each 2,000 albums are too many."""
    def one_in_fifty(library):
        albums = _rows(library, "select count(*) as n from library.local_albums")[0]["n"]
        return "select metadata from library.local_albums order by id limit %s", (max(1, albums // 50),)

    measured = _saves_at_three_sizes(
        watcher_repair_inventory, monkeypatch, partial(saves, analysed=False, besides=one_in_fifty),
        analysed=False, numbered=numbered)
    with pytest.raises(AssertionError, match="rows"):
        _assert_reads_do_not_grow_with_the_library("a save that reads one album in fifty", *measured)


STATISTICS_STATES = {"never-analysed": False, "inventory-analysed": True, "all-analysed": "all"}
STATISTICS_PARAMETERS = pytest.mark.parametrize(
    "analysed", list(STATISTICS_STATES.values()), ids=list(STATISTICS_STATES))


@STATISTICS_PARAMETERS
def test_live_a_joint_artist_save_reads_and_runs_the_same_at_three_library_sizes(
        watcher_repair_inventory, analysed, monkeypatch):
    """An artist edit stores the split track artist and the album's guest credit (the complete build's rows over
    the edited album): the statements stay the same and the rows read stay flat from 2,001 to 6,001 albums."""
    _assert_reads_do_not_grow_with_the_library("joint artist save", *_saves_at_three_sizes(
        watcher_repair_inventory, monkeypatch, partial(_joint_artist_changes, analysed=analysed), analysed=analysed))


def _component_sizes(monkeypatch):
    """The album count of every relation component a save or its drain loads, in call order."""
    from music_app.services import scoped_relation_projection as scoped

    sizes = []
    load = scoped._load_affected_component

    def counted_load(*args, **kwargs):
        result = load(*args, **kwargs)
        sizes.append(len(result[0]))
        return result

    monkeypatch.setattr(scoped, "_load_affected_component", counted_load)
    return sizes


def _blank_album_joint_artist(fixture, guest, *, adapter=None):
    """(d)'s edit: the album's second track gets a blank Album and a joint credit led by its own artist; its
    siblings keep it in the album. The first track, which the seeder clones, stays as seeded."""
    adapter = adapter or fixture.adapter
    track = fixture.tracks[1]
    previous = {track["path"]: dict(track)}
    updated = {track["path"]: {**track, "album": "", "artist": f"Owner feat. {guest}"}}
    options = dict(changed_paths=set(previous), previous_file_entries=previous, updated_file_entries=updated,
                   changed_field_names={"artist"} | ({"album"} if track["album"] else set()))
    adapter.validate_structural_tag_edit(**options)
    result = adapter.persist_structural_tag_edit(**options)
    fixture.tracks = [fixture.tracks[0], updated[track["path"]], *fixture.tracks[2:]]
    return result


def _restore_blank_album_track(fixture):
    """Unmeasured: the second track gets its Album and own artist back, so the next measured save is again the
    same blank-Album edit, not an artist edit of a track already blank."""
    track = fixture.tracks[1]
    previous = {track["path"]: dict(track)}
    updated = {track["path"]: {**track, "album": ALBUM, "artist": "Owner"}}
    options = dict(changed_paths=set(previous), previous_file_entries=previous, updated_file_entries=updated,
                   changed_field_names={"album", "artist"})
    fixture.adapter.validate_structural_tag_edit(**options)
    fixture.adapter.persist_structural_tag_edit(**options)
    fixture.tracks = [fixture.tracks[0], updated[track["path"]], *fixture.tracks[2:]]


def _assert_blank_album_track_saved(fixture, guest):
    """The edited track stores the blank Album and its new artist, and stays in the saved album."""
    track = fixture.tracks[1]
    row = _rows(fixture, """
        select albums.title, files.metadata #>> '{scan_cache,file_entry,album}' as album,
               files.metadata #>> '{scan_cache,file_entry,artist}' as artist
        from library.local_track_files files join library.local_tracks tracks on tracks.id = files.track_id
        join library.local_albums albums on albums.id = tracks.album_id where files.private_path = %s""",
        (track["path"],))[0]
    assert dict(row) == {"title": ALBUM, "album": "", "artist": f"Owner feat. {guest}"}, row


def test_live_a_blank_album_save_leaves_a_stale_file_row_alone(numbered_library, monkeypatch):
    """A path's one file row (paths are unique) that is stale is not an edit's file: the save is refused, the
    refusal names that path for the readable message, and neither the row nor its track changes."""
    from music_app.services.scan_cache_persistence import StructuralTagEditTracksNotCurrent

    fixture = numbered_library
    _hold_background_owners(monkeypatch)
    path = fixture.tracks[1]["path"]
    stored = """select files.metadata as file, tracks.metadata as track, tracks.album_id, tracks.artist_id
                from library.local_track_files files join library.local_tracks tracks on tracks.id = files.track_id
                where files.private_path = %s"""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        # The flag is generated from the stored scan-cache state.
        connection.execute("""update library.local_track_files
            set metadata = jsonb_set(metadata, '{scan_cache,stale}', 'true') where private_path = %s""", (path,))
        assert connection.execute("select scan_cache_stale from library.local_track_files where private_path = %s",
                                  (path,)).fetchone()["scan_cache_stale"] is True
    before = _rows(fixture, stored, (path,))

    with pytest.raises(StructuralTagEditTracksNotCurrent) as refused:
        _blank_album_joint_artist(fixture, "Wick Guest")

    assert refused.value.paths == [path]
    assert _rows(fixture, stored, (path,)) == before


def test_live_a_blank_album_track_without_numbered_neighbours_becomes_a_loose_track(library, monkeypatch):
    """A blank Album on a track whose siblings all carry the same number gives no sibling evidence (the owner's
    rule, infer_blank_album_membership): the save leaves it loose, as a complete build would. Its entry keeps the
    edit, and the album keeps its other tracks."""
    fixture = library
    _hold_background_owners(monkeypatch)
    edited = fixture.tracks[1]["path"]
    _blank_album_joint_artist(fixture, "Wick Guest")
    rows = {row["private_path"]: dict(row) for row in _rows(fixture, """
        select files.private_path, tracks.album_id, albums.title,
               files.metadata #>> '{scan_cache,file_entry,album}' as album,
               files.metadata #>> '{scan_cache,file_entry,artist}' as artist
        from library.local_track_files files join library.local_tracks tracks on tracks.id = files.track_id
        left join library.local_albums albums on albums.id = tracks.album_id""")}
    loose = rows.pop(edited)
    assert (loose["album_id"], loose["album"], loose["artist"]) == (None, "", "Owner feat. Wick Guest"), loose
    assert {(row["title"], row["album"], row["artist"]) for row in rows.values()} == {(ALBUM, ALBUM, "Owner")}, rows
    assert len(rows) == 2, rows


@STATISTICS_PARAMETERS
def test_live_a_blank_album_joint_artist_save_reads_and_runs_the_same_at_three_library_sizes(
        watcher_repair_inventory, analysed, monkeypatch):
    """(d)'s edit, a blank Album and a joint credit on a track its numbered siblings keep: the statements stay the
    same and the rows read stay flat from 2,001 to 6,001 albums."""
    _assert_reads_do_not_grow_with_the_library("blank album joint artist save", *_saves_at_three_sizes(
        watcher_repair_inventory, monkeypatch, partial(_blank_album_joint_artist_changes, analysed=analysed),
        analysed=analysed, numbered=True))


@STATISTICS_PARAMETERS
def test_live_a_joint_artist_save_reads_its_artists_albums_not_the_library(
        no_autovacuum, library, analysed, monkeypatch):
    """An artist with 200 albums: a joint-artist save on one of them reads in proportion to those albums, at a
    small constant per album, and no more in a larger library. Three points: 20 of the artist's albums in a
    library of 2,020, 200 in 2,200, and 200 in 6,001. The first pair isolates the artist's albums (180 added);
    the second pair isolates the library around them (3,801 added). The ordered-cover identity check, which
    looks for the artist's album of the saved title twice per save, reads that album and not the artist's.

    What still grows with the artist, about 17 rows per album, is the artist's own gallery rows: the membership
    read of the gallery publication (8 per album) and its change log (2), then the relation facts and the
    projection state of each album. A save that changes the artist's credit republishes those rows."""
    fixture = library
    _hold_background_owners(monkeypatch)
    adapter, counted = _counting_adapter(fixture)
    components = _component_sizes(monkeypatch)
    if not analysed:
        _set_statistics(fixture, analysed=False)
    _seed_albums(fixture, 2000, tag="unrelated", analyse=analysed)
    _seed_albums(fixture, 19, tag="family", own_artist=False, analyse=analysed)
    components.clear()
    twenty = _measure_save(fixture, "Wick Guest", adapter, counted, edit=_joint_artist)
    cover_checks = {"twenty": _rows_read_by(counted, COVER_IDENTITY_CHECK)}
    read = {"twenty": max(components, default=0)}
    _seed_albums(fixture, 180, tag="relatives", own_artist=False, analyse=analysed)
    components.clear()
    two_hundred = _measure_save(fixture, "Ember Guest", adapter, counted, edit=_joint_artist)
    cover_checks["two_hundred"] = _rows_read_by(counted, COVER_IDENTITY_CHECK)
    read["two_hundred"] = max(components, default=0)
    _seed_albums(fixture, 3801, tag="more", analyse=analysed)
    components.clear()
    in_6001 = _measure_save(fixture, "Lamp Guest", adapter, counted, edit=_joint_artist)
    read["in_6001"] = max(components, default=0)
    # The artist's albums are what the save read: the bound below measures them, not an empty component.
    assert read == {"twenty": 20, "two_hundred": 200, "in_6001": 200}, f"The save's relation component: {read}."

    per_album = (two_hundred[1] - twenty[1]) / 180
    print("joint artist save, (statements, rows read, seconds, per table) at 20 of 2,020, 200 of 2,200 and 200 of "
          "6,001 albums:", twenty, two_hundred, in_6001, f"rows per added album of the artist={per_album:.1f}")
    assert twenty[0] == two_hundred[0] == in_6001[0], (
        f"The save's statements grew: {twenty[0]}, {two_hundred[0]}, {in_6001[0]}.")
    assert cover_checks["two_hundred"] - cover_checks["twenty"] <= SIZE_GROWTH_ROWS, (
        f"The ordered-cover identity check read the artist's albums: {cover_checks}.")
    assert per_album <= COMPONENT_ROWS_PER_ALBUM, (
        f"The artist's albums cost {per_album:.1f} rows each: {twenty} vs {two_hundred}.")
    assert in_6001[1] - two_hundred[1] <= SIZE_GROWTH_ROWS, (
        f"The save's rows read grew with the library around the artist: {two_hundred} vs {in_6001}.")


# (e) 6.5: a save reads its album's relation component (every album of the same artist). That is affected-set
# work: it grows with that artist's albums at a small constant per album, never with the library. The
# unrelated library is the same 500 one-artist albums in both measurements.

COMPONENT_ROWS_PER_ALBUM = 25


def test_live_a_save_reads_its_artist_component_at_a_small_constant_per_album(no_autovacuum, library, monkeypatch):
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


def _album_track_index_reads(fixture):
    """(scans, entries read) so far of the index an album's tracks are read through."""
    _rows_read(fixture)  # Every backend's pending statistics have flushed.
    row = _rows(fixture, """select idx_scan, idx_tup_read from pg_stat_user_indexes
                            where schemaname = 'library' and indexrelname = 'local_tracks_album_id_idx'""")[0]
    return int(row["idx_scan"] or 0), int(row["idx_tup_read"] or 0)


def _dead_album_track_entries(fixture):
    """The index entries under the saved album's id that none of its tracks stands behind: a bitmap read of the
    index returns every entry, and the table keeps the tracks. The planner settings end with the transaction."""
    with isolatedPostgres._connect(fixture.setup_url) as connection, connection.transaction(force_rollback=True):
        connection.execute("set local enable_seqscan = off")
        connection.execute("set local enable_indexscan = off")
        table = connection.execute(
            """explain (analyze, format json) select tracks.id from library.local_tracks tracks
               where tracks.album_id = (select album_id from library.local_tracks first
                                        join library.local_track_files files on files.track_id = first.id
                                        where files.private_path = %s)""",
            (fixture.tracks[0]["path"],)).fetchone()["QUERY PLAN"][0]["Plan"]
    index = next(node for node in table["Plans"] if node["Node Type"] == "Bitmap Index Scan")
    assert (table["Node Type"], index["Index Name"]) == ("Bitmap Heap Scan", "local_tracks_album_id_idx"), table
    return int(float(index["Actual Rows"])) - int(float(table["Actual Rows"]))


def test_live_a_repeated_blank_album_save_reads_more_only_by_the_index_entries_its_edits_left(
        numbered_library, monkeypatch):
    """Why (d)'s blank-Album save reads more from one save to the next without statistics. Each blank-and-restore
    cycle moves a track out of its album and back, and the old row versions' index entries stay under the album
    until a vacuum. Without statistics the album's tracks are read through a bitmap, which returns those entries
    on every read and never marks them. So in a library that stays the same size the save reads the album's
    tracks the same number of times in every cycle, and reads at most the entries a cycle left, once per read,
    more than the cycle before."""
    fixture = numbered_library
    _hold_background_owners(monkeypatch)
    adapter, counted = _counting_adapter(fixture)
    _set_statistics(fixture, analysed=False)
    _seed_albums(fixture, 2000, analyse=False)

    cycles = []
    for guest in ("Wick Guest", "Ember Guest", "Lamp Guest", "Reed Guest"):
        dead = _dead_album_track_entries(fixture)
        scans, entries = _album_track_index_reads(fixture)
        _measure_save(fixture, guest, adapter, counted, edit=_blank_album_joint_artist)
        scans_after, entries_after = _album_track_index_reads(fixture)
        cycles.append((dead, scans_after - scans, entries_after - entries))
        _restore_blank_album_track(fixture)

    print("repeated blank album save, (entries left under the album, reads of its tracks' index, entries read) "
          "per cycle:", cycles)
    assert len({reads for _dead, reads, _entries in cycles}) == 1, (
        f"The save read the album's tracks a different number of times from cycle to cycle: {cycles}.")
    for (dead, reads, entries), (later_dead, _reads, later_entries) in zip(cycles, cycles[1:]):
        assert later_dead > dead, f"A cycle left no index entries behind, so this test measures nothing: {cycles}."
        assert later_entries - entries <= (later_dead - dead) * reads, (
            f"The save read more index entries than its own cycles left behind, once per read: {cycles}.")


# The functions that run a save's main statement; a blank Album's save has its own.
MAIN_STATEMENTS = (" _persist_structural_tag_edit_group", " _persist_blank_album_tag_edit")


def _counting_adapter(fixture, *, besides=None):
    """``besides`` (the library -> a statement and its parameters) is read too, before the save's main statement."""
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
            # This transaction's own reads of the inventory tables, visible at once in the same session. Index
            # entries count too: a bitmap over a whole library's index reads them without fetching a table row.
            return self._connection.execute(
                """select (select coalesce(sum(coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0)), 0)
                           from pg_stat_xact_user_tables
                           where schemaname = 'library' and relname = any(%(tables)s))
                        + (select coalesce(sum(pg_stat_get_xact_tuples_returned(indexes.indexrelid)), 0)
                           from pg_index indexes
                           join pg_class tables on tables.oid = indexes.indrelid
                           join pg_namespace schemas on schemas.oid = tables.relnamespace
                           where schemas.nspname = 'library' and tables.relname = any(%(tables)s)) as n""",
                {"tables": ["local_albums", "local_tracks", "local_track_files", "local_artists",
                            "local_album_featured_artists"]},
            ).fetchone()["n"]

        def _album_song_reads(self):
            row = self._connection.execute(
                """select pg_stat_get_xact_numscans(oid) as scans, pg_stat_get_xact_tuples_returned(oid) as entries
                   from pg_class where oid = 'library.local_tracks_album_id_idx'::regclass""").fetchone()
            return int(row["scans"] or 0), int(row["entries"] or 0)

        def execute(self, sql, *args, **kwargs):
            statement = " ".join(str(sql).split())
            counted.append(statement[:80])
            # Both reads run in the statement's own transaction, where its counts are visible at once. A
            # failing read fails the test here, with its own error: swallowed, it would leave that
            # transaction aborted and the save failing later under another name.
            if besides and _app_caller().endswith(MAIN_STATEMENTS):
                self._connection.execute(*besides(fixture)).fetchall()
            before = self._inventory_rows_read()
            songs_before = self._album_song_reads()
            cursor = self._connection.execute(sql, *args, **kwargs)
            read = self._inventory_rows_read() - before
            songs = [now - then for now, then in zip(self._album_song_reads(), songs_before)]
            if songs[0]:
                print(f"DIAGNOSIS album songs index: {songs[0]} scans, {songs[1]} entries: "
                      f"{_app_caller()} | {statement[:160]}")
            if read >= 20:
                counted.heavy.append((int(read), f"{_app_caller()} | {statement[:200]}"))
            return cursor

    class Counted(list):
        def clear(self):
            super().clear()
            self.heavy = []

    counted = Counted()
    counted.clear()
    adapter = PostgresScanCacheAdapter(fixture.config, connect=lambda url: Counting(isolatedPostgres._connect(url)))
    return adapter, counted


COVER_IDENTITY_CHECK = "_assert_ordered_cover_structural_identity_preserved"


def _rows_read_by(counted, caller):
    """Rows and index entries the last measured save read in the statements ``caller`` ran (those of 20 or more)."""
    return sum(read for read, statement in counted.heavy if f" {caller} | " in statement)


def _measure_save(fixture, title, adapter, counted, *, edit=None):
    """(statements, rows read, seconds, rows read per table) for one save (an album rename unless ``edit``
    says otherwise) and the journal owner's drain it queues, both on counted connections."""
    counted.clear()
    states = []
    before = _rows_read(fixture, states)
    began = time.perf_counter()
    (edit or _rename)(fixture, title, adapter=adapter)
    from music_app.services.scoped_relation_projection import ensure_pending_relation_projection_ready
    ensure_pending_relation_projection_ready(fixture.config, connect=adapter._connect)
    seconds = round(time.perf_counter() - began, 3)
    after = _rows_read(fixture, states)
    print(f"edits always save, {title!r}: table states before and after the save: {states}")
    tables = {table: after.get(table, 0) - before.get(table, 0) for table in after}
    for read, statement in sorted(counted.heavy, reverse=True):
        print(f"edits always save, {title!r}: {read} inventory rows and index entries read by: {statement}")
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
    saved album's artist (its relation component, which (e) measures) but still its own folder.

    Every artist a clone names is its own (or, with ``own_artist=False``, the saved album's owner): its file
    entry's artist fields and its album's artist lists; its file entry's album and path are its own too. A
    clone never copies the tags an earlier save left on the source track, so a guest edited in before the seed
    is not on every clone, and a read by the edited names meets the saved album's component, not the library.
    _assert_clones_name_only_themselves checks that after every seed. ``analyse`` True analyses the inventory
    tables, leaving the relation tables as a rebuild does; "all" analyses those too (production's daily state)."""
    artist_name = f"'{tag} artist ' || n"
    album_title = f"'{tag} album ' || n"
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        source = connection.execute(
            """select files.id as file_id, tracks.id as track_id, tracks.album_id from library.local_track_files files
               join library.local_tracks tracks on tracks.id = files.track_id where files.private_path = %s""",
            (fixture.tracks[0]["path"],)).fetchone()
        owner_name = """(select owner.name from library.local_artists owner
            where owner.id = (select artist_id from library.local_albums where id = %(album)s))"""
        clone_artist = artist_name if own_artist else owner_name
        forbidden = _saved_album_names(connection, source["album_id"], keep_owner=not own_artist)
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
        clone["metadata"] = _with_own_artist("source.metadata", clone_artist,
                                             replaced=("album_artist",), listed=("artists",), emptied=("featured_artists",))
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
        entry = (_with_own_artist("source.metadata #> '{scan_cache,file_entry}'", clone_artist,
                                  replaced=("artist", "album_artist"), listed=("artists", "album_artists"))
                 + f" || jsonb_build_object('album', {album_title}, 'path', {moved.format(path='source.private_path')})")
        clone = {"track_id": "tracks.id", "private_path": moved.format(path="source.private_path"),
                 "relative_path": moved.format(path="source.relative_path"),
                 "metadata": f"""case when source.metadata #> '{{scan_cache,file_entry}}' is null then source.metadata
                     else jsonb_set(source.metadata, '{{scan_cache,file_entry}}', {entry}) end"""}
        files = _catalog_columns(connection, "local_track_files")
        connection.execute(
            f"""insert into library.local_track_files ({", ".join(files)})
                select {", ".join(clone.get(column, f"source.{column}") for column in files)}
                from library.local_track_files source cross join generate_series(1, %(count)s) n
                join library.local_tracks tracks on tracks.library_id = (
                  select library_id from library.local_tracks where id = source.track_id)
                 and tracks.track_key = {track_key}
                where source.id = %(file)s""", {"count": count, "file": source["file_id"], "album": source["album_id"]})
    if analyse:
        _vacuum_and_analyse(fixture)
    _finish_live_reconciliation(fixture.config)
    if analyse == "all":
        _analyse_relation_tables(fixture)
    _assert_clones_name_only_themselves(fixture, tag, count, forbidden)


RELATION_TABLES = ("library.local_relation_album_facts", "library.local_relation_projection_entries",
                   "library.local_relation_compatibility_entries")


def _analyse_relation_tables(fixture):
    """Production's daily state: autovacuum has analysed the relation tables too, not only the inventory. Without
    it the reconciliation has just filled them, as after a rebuild."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("analyze " + ", ".join(RELATION_TABLES))


def _saved_album_names(connection, album_id, *, keep_owner):
    """Every artist name the saved album carries now (its owner, its tracks' artists, its credited artists) and
    each part of a joint one: what no clone may name. ``keep_owner`` leaves out the owner itself, whom the
    clones of its own component name."""
    rows = connection.execute("""
        select owner.name as name, true as is_owner from library.local_albums albums
        join library.local_artists owner on owner.id = albums.artist_id where albums.id = %(album)s
        union select artist.name, false from library.local_tracks tracks
        join library.local_artists artist on artist.id = tracks.artist_id where tracks.album_id = %(album)s
        union select files.metadata #>> '{scan_cache,file_entry,artist}', false from library.local_track_files files
        join library.local_tracks tracks on tracks.id = files.track_id where tracks.album_id = %(album)s
        union select artist.name, false from library.local_album_featured_artists credit
        join library.local_artists artist on artist.id = credit.artist_id where credit.album_id = %(album)s""",
        {"album": album_id}).fetchall()
    owner = {row["name"] for row in rows if row["is_owner"]}
    names = {part.strip() for row in rows if row["name"] for part in row["name"].split(" feat. ")}
    return sorted(name for name in names if name and not (keep_owner and name in owner))


def _assert_clones_name_only_themselves(fixture, tag, count, forbidden):
    """The seed's clones exist, and none names a ``forbidden`` artist (the saved album's) in its file entry, its
    album row, its credits or its relation facts and entries, nor carries the saved album's title or a path but
    its own in its file entry: a field copied from the source is caught here, not by a void measurement."""
    patterns = [f"%{name}%" for name in forbidden]
    keys = [f"%{name.casefold()}%" for name in forbidden]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        found = connection.execute("""
            with clones as (select albums.id, albums.title, albums.metadata from library.local_albums albums
                            where albums.title like %(titles)s),
            files as (select clones.id as album_id, clones.title, files.private_path,
                             files.metadata #> '{scan_cache,file_entry}' as entry
                      from clones join library.local_tracks tracks on tracks.album_id = clones.id
                      join library.local_track_files files on files.track_id = tracks.id)
            select (select count(*) from clones) as clones,
              (select count(*) from files where concat_ws(' ', entry ->> 'artist', entry ->> 'album_artist',
                   entry -> 'artists', entry -> 'album_artists') ilike any(%(patterns)s::text[])) as file_artists,
              (select count(*) from files where entry ->> 'album' is distinct from title
                   or entry ->> 'path' is distinct from private_path) as file_album_or_path,
              (select count(*) from clones where concat_ws(' ', metadata ->> 'album_artist', metadata -> 'artists',
                   metadata -> 'featured_artists') ilike any(%(patterns)s::text[])) as album_artists,
              (select count(*) from library.local_album_featured_artists credit
                   join library.local_artists artist on artist.id = credit.artist_id
                   where credit.album_id in (select id from clones) and artist.name ilike any(%(patterns)s::text[])) as credits,
              (select count(*) from library.local_relation_album_facts facts
                   where facts.album_id in (select id from clones)
                     and exists (select from unnest(facts.connection_keys) key
                                 where key like 'artist:%%' and key ilike any(%(keys)s::text[]))) as relation_facts""",
            {"titles": f"{tag} album %", "patterns": patterns, "keys": keys}).fetchone()
        clone_names = [f"{tag} artist {n}" for n in range(1, count + 1)]
        entries = {table: connection.execute(f"""
            select count(*) as n from library.{table} entry, unnest(entry.artist_names) clone_name
            where clone_name = any(%(clones)s::text[]) and array_to_string(entry.artist_names, ' ') ilike any(%(patterns)s::text[])""",
            {"clones": clone_names, "patterns": patterns}).fetchone()["n"]
            for table in ("local_relation_projection_entries", "local_relation_compatibility_entries")}
    found = {**dict(found), **entries}
    assert found.pop("clones") == count, f"The seed {tag!r} made no {count} albums: {found}."
    assert not any(found.values()), f"The seed {tag!r} copied the saved album's names or fields: {found}."


def _with_own_artist(document, name, *, replaced=(), listed=(), emptied=()):
    """SQL for ``document`` (a jsonb expression) with each key it has among ``replaced`` set to ``name``, among
    ``listed`` to [name] and among ``emptied`` to []: keys it lacks stay absent, so the shape is the source's."""
    parts = [f"case when {document} ? '{key}' then jsonb_build_object('{key}', {value}) else '{{}}'::jsonb end"
             for keys, value in ((replaced, f"to_jsonb({name})"), (listed, f"jsonb_build_array({name})"),
                                 (emptied, "'[]'::jsonb"))
             for key in keys]
    return " || ".join([f"coalesce({document}, '{{}}'::jsonb)", *parts])


def _vacuum_and_analyse(fixture):
    """The inventory tables as production's are after autovacuum: analysed and vacuumed. VACUUM marks the pages
    the seed filled all-visible, so an index-only scan skips their heap. Left to autovacuum (its insert threshold),
    that vacuum lands before or after a measured save at random, and the save's heap reads differ by about 50 rows
    between the two (930 rows read at 2,001 albums after it, 963 at 6,001 before it)."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.autocommit = True  # VACUUM runs outside a transaction.
        connection.execute("vacuum (analyze) " + ", ".join(INVENTORY_TABLES))


RECORDED_TABLES = ("library.gallery_membership_headers", "library.local_relation_dirty_albums", *INVENTORY_TABLES)
# The inventory tables, whose size is the library's, and the albums' featured artists.
INDEX_READ_TABLES = (*(table.removeprefix("library.") for table in INVENTORY_TABLES), "local_album_featured_artists")


def _rows_read(fixture, states=None):
    """Rows and index entries read per table so far, once every backend's pending statistics have flushed.
    ``states`` also gets the _table_state of that moment, read over the same connection.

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
                if states is not None:
                    states.append(_table_state(reader))
                return current
        previous = current
        time.sleep(0.25)
    return previous


def _table_state(connection):
    """What the rows read alone don't tell, printed with a failed size test: how each table was reached so far
    (whole, or through which index: scans, entries, rows, pages), and what the planner had to go by (pages,
    all-visible pages, live and dead rows, vacuums, analyses). The gallery headers' reads have grown on CI by 18
    to 35 rows between two sizes with no cause found; the index they came through is to be seen here."""
    return {row.pop("relname"): row for row in map(dict, connection.execute("""
        select stats.relname, stats.seq_scan, stats.seq_tup_read, stats.n_live_tup, stats.n_dead_tup,
               stats.vacuum_count + stats.autovacuum_count as vacuums,
               stats.analyze_count + stats.autoanalyze_count as analyses,
               class.reltuples, class.relpages, class.relallvisible,
               pg_relation_size(class.oid) / current_setting('block_size')::int as pages,
               (select jsonb_object_agg(indexes.indexrelname, jsonb_build_array(indexes.idx_scan,
                       indexes.idx_tup_read, indexes.idx_tup_fetch,
                       pg_relation_size(indexes.indexrelid) / current_setting('block_size')::int))
                from pg_stat_user_indexes indexes where indexes.relid = stats.relid) as indexes
        from pg_stat_user_tables stats join pg_class class on class.oid = stats.relid
        where stats.relid = any(%s::text[]::regclass[])""", (list(RECORDED_TABLES),)).fetchall())}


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

    # state binds this function by name when it is first imported. Imported here, before the replacement, it keeps
    # the real one after this test; first imported by the watcher pass below, it kept the replacement for the rest
    # of the run (run 51551783736: a later start-up test got {"ready": True} back).
    from music_app.services import state

    started = []
    for owner in (relation_projection_postgres, state):
        monkeypatch.setattr(owner, "ensure_relation_projection_ready",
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
        no_autovacuum, library, monkeypatch):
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
