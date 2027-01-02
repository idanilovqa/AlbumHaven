"""A new library's first scan ends without publishing the whole library once more: its batches stored every folder.
What it leaves must be what that whole publication left, for awkward albums, CUE sheets, files that go away while it
runs, and everything a user chose or saved meanwhile. Real scan state machine and real Postgres, made-up media."""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from threading import Lock

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py import test_album_choices_after_scan_postgres as choices
from tests.py import test_bulk_save_statistics_postgres as planner
from tests.py import test_cue_edit_during_a_scan_postgres as cue
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _finish_live_reconciliation, watcher_repair_inventory,
)
from tests.py.test_scan_batch_writes_postgres import _entries

# Ids and the times of writing differ between two libraries that hold the same.
_NOT_COMPARED = ["id", "library_id", "artist_id", "album_id", "track_id", "library_root_id", "created_at", "updated_at",
                 "last_seen_at", "first_seen_at", "program_id", "source_id", "media_source_id"]
_STORED = {
    "album": """select albums.album_key as name, to_jsonb(albums) - %(drop)s::text[]
                  || jsonb_build_object('artist', artists.name) as row
                from library.local_albums albums left join library.local_artists artists on artists.id = albums.artist_id""",
    "song": """select files.private_path || ' | ' || tracks.track_key as name,
                 to_jsonb(tracks) - %(drop)s::text[] || jsonb_build_object(
                   'album', albums.album_key, 'artist', artists.name, 'missing', files.scan_cache_stale) as row
               from library.local_track_files files join library.local_tracks tracks on tracks.id = files.track_id
               left join library.local_albums albums on albums.id = tracks.album_id
               left join library.local_artists artists on artists.id = tracks.artist_id""",
    "credit": """select albums.album_key || ' | ' || artists.name || ' | ' || credits.featured_kind as name,
                   to_jsonb(credits) - %(drop)s::text[] as row
                 from library.local_album_featured_artists credits
                 join library.local_albums albums on albums.id = credits.album_id
                 join library.local_artists artists on artists.id = credits.artist_id""",
    "gallery": """select left(entries.scope_key, 8) || ' | ' || entries.artist_id || ' | ' || entries.album_key as name,
                    to_jsonb(entries) - %(drop)s::text[] as row from library.gallery_membership_entries entries""",
    "relations": """select section.key as name, jsonb_build_object('value', section.value) as row
                    from library.libraries libraries, jsonb_each(library.local_relation_views(libraries.id)) section
                    where libraries.name = 'Local Library'""",
    "CUE song": """select segments.program_ordinal::text as name,
                     jsonb_build_object('title', tracks.title, 'start', segments.start_frame) as row
                   from library.cue_track_segments segments
                   join library.cue_programs programs on programs.id = segments.program_id and programs.is_active
                   join library.local_tracks tracks on tracks.id = segments.track_id""",
}


@pytest.fixture(autouse=True)
def _no_refresh_after_the_test(monkeypatch):
    from music_app.services import gallery_projection_postgres

    monkeypatch.setattr(gallery_projection_postgres, "schedule_full_gallery_projection_refresh",
                        lambda *_arguments, **_options: None)


@pytest.fixture
def new_library(watcher_repair_inventory):  # noqa: F811
    """A library with folders configured and nothing scanned, as its first start leaves it."""
    _prepare_as_start_up_does(watcher_repair_inventory.config)
    return watcher_repair_inventory


def _prepare_as_start_up_does(config):
    """Start-up publishes an empty library's relations and gallery: a first scan's batches then keep both current."""
    from music_app.services.gallery_projection_postgres import (
        ensure_gallery_projection_ready, root_gallery_header_missing,
    )
    from music_app.services.relation_projection_postgres import ensure_relation_projection_ready

    assert ensure_relation_projection_ready(config)["ready"]
    ensure_gallery_projection_ready(config)
    assert not root_gallery_header_missing(config)


def _start_over(fixture):
    from music_app.services import postgres_connections
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore

    isolatedPostgres.quiesce_background_executors()
    postgres_connections.close_pools()
    isolatedPostgres.reset_to_prepared_baseline(fixture.setup_url, fixture.runtime_url)
    PostgresLibraryRootSettingsStore(fixture.config).save_settings({
        "main_library_roots": [fixture.roots[0]], "hoarding_library_roots": [fixture.roots[1]], "new_arrivals_roots": []})
    _prepare_as_start_up_does(fixture.config)


def _scan(fixture, entries, *, previous=None, changed=None, meanwhile=lambda: None, sheets=None):
    """A scan that reads `entries`, through the app's own scan and its own ends. `meanwhile` runs once every batch is
    stored and before the scan's end. Returns the process's library and the ends that ran."""
    from music_app.services import scan_state, state as state_service

    config = {**fixture.config, "CACHE_MAX_AGE_SECONDS": 0}
    library_state = {
        "file_cache": dict(previous or {}), "albums": [], "last_scan": 2.0 if previous else 0.0,
        "scan_mode": "background", "scan_in_progress": True, "relation_views": {"artists": []},
        "relation_projection_ready": True, "relation_projection_rebuild_reason": "healthy",
    }
    folders, ends = {}, []
    for path, entry in entries.items():
        folders.setdefault((entry["library_root_id"], str(Path(path).parent)), {})[path] = entry

    def walk(*, publication_state, on_entries_ready, **_options):
        publication_state["observed_library_root_ids"] = {root["id"] for root in fixture.roots}
        for (root_id, folder), songs in folders.items():
            read = set(songs) & set(entries if changed is None else changed)
            on_entries_ready(root_id, {folder: songs}, False, frozenset(read))
        if sheets is not None:
            publication_state["_cue_source_candidates"] = sheets()
        return dict(entries), 3.0

    def ending(name, end):
        def run(**options):
            if not ends:
                meanwhile()
            ends.append(name)
            return end(library_state, config, **options)
        return run

    scan_state.refresh_library_state(
        library_state, config=config, logger=logging.getLogger("first-scan"), force=True, cache_lock=Lock(),
        scan_music_incremental=walk,
        refresh_relation_views=ending("whole", state_service.refresh_relation_views_for_state),
        finish_quick_scan=ending("short", state_service.finish_quick_scan_for_state),
        start_manual_cover_refresh=lambda **_options: {}, start_background_cover_refresh=lambda **_options: None,
        request_relation_catch_up=lambda: None,
    )
    assert library_state["scan_outcome"] == "completed", library_state.get("last_error")
    _finish_live_reconciliation(config)
    return library_state, ends


def _first_scan(fixture, entries, **options):
    library_state, ends = _scan(fixture, entries, **options)
    assert ends == ["short"], "the first scan published its whole library once more"
    return library_state


def _song(fixture, relative, *, root=0, **tags):
    """A file and its reading, with one time of writing: two libraries made of it can be compared."""
    entry = fixture.entry(relative, root=root)
    os.utime(entry["path"], (1_700_000_000, 1_700_000_000))
    return {**entry, "mtime": 1_700_000_000.0, **tags}


def _in_any_order(value):
    if isinstance(value, dict):
        return {name: _in_any_order(one) for name, one in value.items()}
    return sorted((_in_any_order(one) for one in value), key=repr) if isinstance(value, list) else value


def _stored(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {(kind, str(row["name"])): _in_any_order(row["row"]) for kind, query in _STORED.items()
                for row in connection.execute(query, {"drop": _NOT_COMPARED}).fetchall()}


def _differences(one, other):
    return {key: (one.get(key), other.get(key)) for key in one.keys() | other.keys() if one.get(key) != other.get(key)}


def _after_both_ends(fixture, monkeypatch, scan):
    """What is stored after the first scan's own end, and after the whole publication it used to end with."""
    scan(["short"])
    short = _stored(fixture)
    _start_over(fixture)
    monkeypatch.setattr(type(fixture.adapter), "stores_any_file", lambda _adapter: True, raising=False)
    scan(["whole"])
    return short, _stored(fixture)


def _awkward_library(fixture):
    def songs(folder, count, artist, album, *, root=0, first=1, each=lambda _number: {}, **tags):
        made = {}
        for number in range(first, first + count):
            entry = _song(fixture, f"{folder}/{number:02d}.flac", root=root, album_artist=artist, artist=artist,
                          album=album, track_number=number, title=f"Song {number}", **tags)
            made[entry["path"]] = {**entry, **each(number)}
        return made

    return {
        **songs("Artist A/Plain", 3, "Artist A", "Plain"),
        **songs("Artist B/Years", 3, "Artist B", "Years", each=lambda number: {"year": 1999 if number == 2 else 2026}),
        **songs("Artist C/Discs/CD1", 3, "Artist C", "Discs", disc_number=1),
        **songs("Artist C/Discs/CD2", 3, "Artist C", "Discs", disc_number=2),
        **songs("Artist D/Two Years/CD1", 3, "Artist D", "Two Years", disc_number=1, year=2001),
        **songs("Artist D/Two Years/CD2", 3, "Artist D", "Two Years", disc_number=2, year=2002),
        **songs("Artist E/Twice 1990", 3, "Artist E", "Twice", year=1990),
        **songs("Artist E/Twice 2010", 3, "Artist E", "Twice", year=2010),
        **songs("Artist F/Copy", 3, "Artist F", "Copy"),
        **songs("Artist F/Copy", 3, "Artist F", "Copy", root=1, library_root_category="hoard"),
        **songs("Artist G/Halves one", 2, "Artist G", "Halves"),
        **songs("Artist G/Halves two", 2, "Artist G", "Halves", first=3),
        **songs("Artist H/Blank", 3, "Artist H", "Blank", each=lambda number: {"album": "" if number == 3 else "Blank"}),
        **songs("Various/Sampler", 4, "Various Artists", "Sampler", each=lambda number: {"artist": f"Guest {number}"}),
        **songs("Artist I/Guests", 3, "Artist I", "Guests",
                each=lambda number: {"artist": "Artist I feat. Guest 1"} if number == 2 else {}),
        **songs("Élan/First", 3, "Élan", "First"),
        **songs("ELAN/Second", 3, "ELAN", "Second"),
        **songs("Artist J/Edition", 3, "Artist J", "Edition"),
        **songs("Artist J/Edition (Deluxe)", 4, "Artist J", "Edition", edition="Deluxe"),
        **songs("Artist K", 2, "Artist K", ""),
    }


def test_live_a_first_scan_leaves_what_its_whole_publication_left(new_library, monkeypatch):
    from music_app.services.library_roots import library_root_cache_identity
    from music_app.services.relation_projection_postgres import ensure_relation_projection_ready

    fixture = new_library
    entries = _awkward_library(fixture)
    memory, asked = {}, []
    changed_since = type(fixture.adapter).load_inventory_published_since
    monkeypatch.setattr(type(fixture.adapter), "load_inventory_published_since",
                        lambda adapter, *args, **kwargs: (asked.append(1), changed_since(adapter, *args, **kwargs))[1])

    def scan(ends):
        library_state, ran = _scan(fixture, entries)
        assert ran == ends
        # Its own end advances the inventory revision exactly once; any other step would look like a user's save.
        assert ends == ["whole"] or asked == [], "nobody saved anything, and the scan read what was saved meanwhile"
        memory[ends[0]] = {name: library_state.get(name) for name in ("relation_views", "relations_total")}
        # The next start finds a finished scan and current relations, and builds neither again.
        loaded = fixture.adapter.load_snapshot_strict(library_root_cache_identity(fixture.config))
        assert (set(loaded[0]), loaded[1]) == (set(entries), 3.0)
        ready = ensure_relation_projection_ready(fixture.config)
        assert (ready["ready"], ready["rebuild_reason"], ready["startup_rebuilt"]) == (True, "healthy", False)

    short, whole = _after_both_ends(fixture, monkeypatch, scan)
    assert _differences(short, whole) == {}
    assert len([1 for kind, _name in short if kind == "song"]) == len(entries)
    assert _in_any_order(memory["short"]) == _in_any_order(memory["whole"]), "the running app knows the same relations"


def _plain_album(fixture):
    return {song["path"]: song for song in (
        _song(fixture, f"Artist A/Plain/{number:02d}.flac", album_artist="Artist A", artist="Artist A", album="Plain",
              track_number=number) for number in (1, 2))}


def _shown_and_waiting(fixture):
    """The albums the gallery shows, and how many album changes still wait to be published."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        shown = connection.execute("select distinct album_key from library.gallery_membership_entries").fetchall()
        waiting = connection.execute("select count(*) as n from library.local_relation_dirty_albums").fetchone()["n"]
    return [row["album_key"] for row in shown], waiting


def test_live_a_first_scan_builds_the_gallery_start_up_did_not(watcher_repair_inventory, monkeypatch):  # noqa: F811
    """Start-up's gallery preparation failed or was skipped. The first page would wait for it until the next start."""
    from music_app.services.gallery_projection_postgres import root_gallery_header_missing
    from music_app.services.relation_projection_postgres import ensure_relation_projection_ready

    fixture = watcher_repair_inventory
    assert ensure_relation_projection_ready(fixture.config)["ready"]
    assert root_gallery_header_missing(fixture.config)
    monkeypatch.setitem(globals(), "_finish_live_reconciliation", lambda _config: None)  # only what the scan leaves

    _first_scan(fixture, _plain_album(fixture))

    assert not root_gallery_header_missing(fixture.config)
    assert _shown_and_waiting(fixture) == (["artist a::plain"], 0)


def test_live_a_first_scan_waits_for_the_gallery_start_up_is_still_preparing(watcher_repair_inventory, monkeypatch):  # noqa: F811
    """Start-up read the empty library before the scan and publishes its gallery while the scan ends: the gallery
    still shows every album the scan stored."""
    from music_app.services import gallery_projection_postgres as gallery, library_browse_postgres as browse
    from music_app.services.relation_projection_postgres import ensure_relation_projection_ready

    fixture = watcher_repair_inventory
    assert ensure_relation_projection_ready(fixture.config)["ready"]
    reading, scan_ends, failed = threading.Event(), threading.Event(), []
    prepare, refresh = browse._prepare_root_gallery_snapshot, gallery.refresh_gallery_after_quick_scan

    def held(*args, **kwargs):
        if threading.current_thread() is start_up:
            reading.set()
            assert scan_ends.wait(60)
        return prepare(*args, **kwargs)

    def start_ups_part():
        try:
            gallery.ensure_gallery_projection_ready(fixture.config)
        except Exception as error:
            failed.append(error)

    def refreshing(*args, **kwargs):
        assert start_up.is_alive() and gallery.root_gallery_header_missing(fixture.config)
        scan_ends.set()
        return refresh(*args, **kwargs)

    monkeypatch.setattr(browse, "_prepare_root_gallery_snapshot", held)
    monkeypatch.setattr(gallery, "refresh_gallery_after_quick_scan", refreshing)
    monkeypatch.setitem(globals(), "_finish_live_reconciliation", lambda _config: None)  # only what the scan leaves
    start_up = threading.Thread(target=start_ups_part, daemon=True)
    start_up.start()
    try:
        assert reading.wait(60)
        _first_scan(fixture, _plain_album(fixture))
    finally:
        scan_ends.set()
        start_up.join(60)

    assert failed == [] and not start_up.is_alive()
    assert _shown_and_waiting(fixture) == (["artist a::plain"], 0)


def test_live_a_first_scan_after_the_apps_own_start(watcher_repair_inventory, monkeypatch):  # noqa: F811
    """Through start-up's own function, with nothing prepared by the test: the gallery it leaves is the one the scan
    keeps current, batch by batch, and a tag save after the scan leaves nothing waiting."""
    from types import SimpleNamespace

    from music_app.services import gallery_projection_postgres as gallery, state as state_service

    fixture = watcher_repair_inventory
    monkeypatch.setattr(state_service, "PostgresLibraryBrowseRepository", lambda _config: SimpleNamespace(
        queue_settings_projection_prewarm=lambda: None))
    app = SimpleNamespace(config=fixture.config, library_state={}, logger=logging.getLogger("first-scan"))
    state_service.ensure_runtime_relation_projection_ready(app)
    assert app.library_state["relation_projection_ready"] is True
    assert not gallery.root_gallery_header_missing(fixture.config)
    monkeypatch.setitem(globals(), "_finish_live_reconciliation", lambda _config: None)  # only what the scan leaves
    entries = _plain_album(fixture)
    _first_scan(fixture, entries)
    assert _shown_and_waiting(fixture) == (["artist a::plain"], 0)

    path, entry = next(iter(entries.items()))
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id=entry["library_root_id"], active_file_entries={path: {**entry, "title": "Another title"}},
        caller="tag_edit")
    assert _shown_and_waiting(fixture) == (["artist a::plain"], 0)


def test_live_a_first_scans_cue_sheet_is_stored_as_its_whole_publication_stored_it(new_library, monkeypatch):
    fixture = new_library

    def scan(ends):
        image = _song(fixture, "Rips/Two Tones/image.flac", album="Two Tones", duration_seconds=20)
        Path(image["path"]).with_name("image.cue").write_text(cue._SHEET, encoding="utf-8")
        plain = _song(fixture, "Owner/Plain/01.flac", album="Plain")
        _state, ran = _scan(fixture, {image["path"]: image, plain["path"]: plain},
                            sheets=lambda: cue._discover(fixture, image))
        assert ran == ends
        assert cue._shown(fixture) == [("First", 0), ("Second", 10 * cue._FRAMES)]

    short, whole = _after_both_ends(fixture, monkeypatch, scan)
    assert _differences(short, whole) == {}


def test_live_files_deleted_and_moved_during_a_first_scan_are_settled_as_before(new_library, monkeypatch):
    """Both went after the scan had read them. The next scan finds the one gone and the other at its new place."""
    fixture = new_library

    def scan(ends):
        kept, deleted, moved = (
            _song(fixture, f"Owner/{album}/01.flac", album=album, title=album) for album in ("Kept", "Deleted", "Moved"))
        target = Path(moved["path"]).parents[1] / "Moved Away" / "01.flac"
        target.unlink(missing_ok=True)
        entries = {entry["path"]: entry for entry in (kept, deleted, moved)}

        def meanwhile():
            Path(deleted["path"]).unlink()
            target.parent.mkdir(exist_ok=True)
            Path(moved["path"]).rename(target)

        _state, ran = _scan(fixture, entries, meanwhile=meanwhile)
        assert ran == ends
        now = {**moved, "path": str(target)}
        _state, ran = _scan(fixture, {kept["path"]: kept, now["path"]: now}, previous=entries, changed={now["path"]})
        assert ran == ["short"]
        isolatedPostgres.quiesce_background_executors()
        _finish_live_reconciliation(fixture.config)
        present = {row["private_path"] for row in choices._rows(
            fixture, "select private_path from library.local_track_files where scan_cache_stale is false")}
        assert present == {kept["path"], now["path"]}

    short, whole = _after_both_ends(fixture, monkeypatch, scan)
    assert _differences(short, whole) == {}


def test_live_what_a_user_chose_and_saved_during_a_first_scan_stands_at_its_end(new_library):
    from music_app.services.edit_state import update_cache_entry_after_repairs

    fixture = new_library
    fixture.config["IMAGE_EXTENSIONS"] = {".jpg"}
    entries = _entries(fixture, 4)
    chosen = next(path for path, entry in entries.items() if entry["album"] == choices.ALBUM)
    saved = next(path for path, entry in entries.items() if entry["album"] == "Album 002")
    steps = {}

    def meanwhile():
        choices._choose(fixture, Path(chosen).parent)
        steps["chosen"] = choices._on_screen(fixture, chosen)
        before = {path: entry for path, entry in entries.items() if entry["album"] == "Album 002"}
        song = Path(saved)
        song.write_bytes(b"media fixture, saved")
        updated = update_cache_entry_after_repairs(song, entries[saved], {"title": "Saved by the user"})
        updated["mtime"] = entries[saved]["mtime"] + 10
        fixture.adapter.persist_structural_tag_edit(
            changed_paths={saved}, previous_file_entries=before, updated_file_entries={**before, saved: updated},
            changed_field_names={"title"})

    library_state = _first_scan(fixture, entries, meanwhile=meanwhile)

    shown = choices._on_screen(fixture, chosen)
    assert shown == steps["chosen"]
    assert (shown["choices"]["cover"], shown["choices"]["rating"], shown["choices"]["songs"]) == ("chosen.jpg", 8, 10)
    title, = choices._rows(fixture, "select tracks.title from library.local_tracks tracks"
                                    " join library.local_track_files files on files.track_id = tracks.id"
                                    " where files.private_path = %s", (saved,))
    assert title["title"] == "Saved by the user"
    assert library_state["file_cache"][saved]["title"] == "Saved by the user", "the running app shows the older title"


@pytest.mark.parametrize("before", ["an interrupted first scan", "a change of the library's folders"])
def test_live_a_scan_of_a_library_that_stores_files_still_publishes_it_whole(new_library, before):
    """Its scan cache is empty as a new library's is; the files of the folders it no longer has must become missing."""
    fixture = new_library
    entries = _entries(fixture, 2)
    first = {path: entry for path, entry in entries.items() if entry["album"] == "Album 000"}
    if before == "an interrupted first scan":
        fixture.adapter.persist_targeted_inventory_mutation(
            root_id="repair-main", active_file_entries=first, rebase_under_lock=lambda _latest: first, caller="scan_batch")
        _finish_live_reconciliation(fixture.config)
    else:
        fixture.seed(*first.values())  # under another identity than the folders the scan walks
        for path in first:
            entries.pop(path)

    _state, ends = _scan(fixture, entries)

    assert ends == ["whole"]
    present = {row["private_path"] for row in choices._rows(
        fixture, "select private_path from library.local_track_files where scan_cache_stale is false")}
    assert present == set(entries)


def test_live_a_first_scan_leaves_the_planner_its_statistics_once(new_library):
    """Its batches refresh none, and the library's first searches come before the server's own analyze."""
    fixture = new_library
    planner._on_tables(fixture, "set (autovacuum_enabled = false)")
    try:
        entries = _entries(fixture, 60)
        assert len(entries) == 600
        before = planner._analyzes(fixture)
        _first_scan(fixture, entries)
        after = planner._analyzes(fixture)
        assert {name: after[name] - before[name] for name in after} == dict.fromkeys(planner.TABLES, 1)
        _state, ends = _scan(fixture, entries, previous=entries, changed=set())
        assert (ends, planner._analyzes(fixture)) == (["short"], after), "a later scan refreshes nothing"
    finally:
        planner._on_tables(fixture, "reset (autovacuum_enabled)")
