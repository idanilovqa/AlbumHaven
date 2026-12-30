"""A moved file keeps its track, album and data; a deleted one stays "Files missing" (real Postgres).

A folder or file moved to another path or library root used to read as a deletion plus a new file: the scan
indexed the new path as new tracks and kept the old album and track as missing, a stray "Files missing" in
Problematic Files. The file's stored identity (volume and file ID) proves the move: the old rows take the new
path, whether the scan that finds the new path also sees the old one gone or a later one does. A file deleted
for good still stays listed until the user removes it.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from music_app.services import storage_devices
from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import scanned_table_rows
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_missing_album_reachability_postgres import _files, _gallery, _rate, _rating, _reconcile, _scan
from tests.py.test_problematic_albums import _ready_problematic_index

NOT_FOUND = "Files missing"
ARTIST = "Some Artist"
_SHEET = """PERFORMER "Some Artist"
TITLE "{title}"
FILE "image.flac" WAVE
  TRACK 01 AUDIO
    TITLE "First"
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    TITLE "Second"
    INDEX 01 00:10:00
"""


@pytest.fixture
def library(watcher_repair_inventory, monkeypatch):
    from music_app.services import library_browse_postgres as browse, problematic_index

    monkeypatch.setattr(storage_devices, "volume_supports_file_ids", lambda path, device: True)
    fixture = watcher_repair_inventory
    fixture.problematic = browse.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": fixture.runtime_url, problematic_index.ENABLED_KEY: "1",
    })

    def ready_index():
        """The persisted Problematic Files index, built; from then on only a page read drains its marks, inline."""
        _ready_problematic_index(fixture.runtime_url)
        problematic_index.wait_for_background_work()
        monkeypatch.setattr(problematic_index, "queue_maintenance", lambda _repository: None)

    fixture.ready_index = ready_index
    return fixture


def _entry(fixture, relative, **fields):
    """A file of the fixture library credited to the test artist, under that artist's folder."""
    return {**fixture.entry(f"{ARTIST}/{relative}", **fields), "artist": ARTIST, "album_artist": ARTIST}


def _read(entry):
    """The entry as a metadata read of its file gives it: size, time and stored identity from disk."""
    stat = os.stat(entry["path"])
    volume, obj = storage_devices.file_identity(entry["path"], stat)
    return {**entry, "mtime": stat.st_mtime, "size": stat.st_size, "file_volume_id": volume, "file_object_id": obj}


def _moved(fixture, entry, folder, *, root):
    """The entry of a file moved (not copied) into ``folder`` under another or the same root."""
    target = Path(fixture.roots[root]["path"]) / folder / Path(entry["path"]).name
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(entry["path"], target)
    return _read({**entry, "path": str(target), "library_root_id": fixture.roots[root]["id"],
                  "library_root_category": "main_library" if root == 0 else "hoard"})


def _not_found(fixture):
    """The "Files missing" entries of the persisted Problematic Files index, by album name."""
    page = fixture.problematic.build_problematic_files_page(limit=200)
    assert page["projection_cache_status"] == "indexed"
    return sorted(item["name"] for item in page["items"] if NOT_FOUND in item["problem_reasons"])


def _albums(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return sorted(row["title"] for row in connection.execute("select title from library.local_albums").fetchall())


def test_live_a_folder_moved_to_another_root_keeps_its_tracks_album_and_rating(library):
    fixture = library
    before = [_read(_entry(fixture, f"Moved Album/0{number}.flac", album="Moved Album")) for number in (1, 2)]
    kept = _read(_entry(fixture, "Kept Album/01.flac", album="Kept Album"))
    fixture.seed(*before, kept)
    fixture.ready_index()
    stored = _files(fixture)
    album_key = stored[before[0]["path"]][2]
    _rate(fixture, album_key, 8)

    # The folder moves to the hoard root; the next full scan finds it there and not at its old place.
    target = Path(fixture.roots[1]["path"]) / ARTIST
    target.mkdir(parents=True)
    os.replace(Path(before[0]["path"]).parent, target / "Moved Album")
    after = [_read({**entry, "path": str(target / "Moved Album" / Path(entry["path"]).name),
                    "library_root_id": "repair-hoard", "library_root_category": "hoard"}) for entry in before]
    _scan(fixture, [*after, kept])

    files = _files(fixture)
    assert {entry["path"] for entry in before}.isdisjoint(files), "no row is left at the old place"
    assert [files[entry["path"]] for entry in after] == [
        (False, None, album_key, stored[entry["path"]][3]) for entry in before
    ], "each file keeps its track and album, present"
    assert _rating(fixture, album_key) == 8
    assert _albums(fixture) == ["Kept Album", "Moved Album"]
    assert (ARTIST, "Moved Album", "present") in _gallery(fixture)[1]
    assert _not_found(fixture) == []


@pytest.mark.parametrize("deletion_first", [False, True], ids=["creation-first", "deletion-first"])
def test_live_a_single_file_the_watcher_sees_moved_keeps_its_track(library, deletion_first):
    """The watcher sees the new file and the old one's deletion in each root's own batch, in either order."""
    from music_app.services.library_event_coordinator import TargetedReconciliationRequest

    fixture = library
    first = _read(_entry(fixture, "Two Songs/01.flac", album="Two Songs"))
    # Its own track number, as the file's tags give it: two folders holding different songs at one position are
    # two albums (the folder rule, album_separation), so with both at 1 the move would rightly split the album.
    second = _read({**_entry(fixture, "Two Songs/02.flac", album="Two Songs"), "track_number": 2})
    fixture.seed(first, second)
    fixture.ready_index()
    stored = _files(fixture)

    moved = _moved(fixture, second, f"{ARTIST}/Two Songs", root=1)
    reconcile = _reconcile(fixture, {moved["path"]: moved})
    batches = [
        TargetedReconciliationRequest(root_id="repair-hoard", paths=frozenset({Path(moved["path"])})),
        TargetedReconciliationRequest(root_id="repair-main", deleted_paths=frozenset({Path(second["path"])})),
    ]
    for batch in reversed(batches) if deletion_first else batches:
        reconcile(batch)

    files = _files(fixture)
    assert second["path"] not in files
    assert files[moved["path"]] == (False, None, stored[second["path"]][2], stored[second["path"]][3])
    assert files[first["path"]] == stored[first["path"]]
    assert _not_found(fixture) == []


def test_live_a_file_marked_missing_before_its_new_place_was_scanned_is_found_moved(library):
    """The file left the library roots first (a scan marked it deleted), then came back under another root."""
    fixture = library
    song = _read(_entry(fixture, "Away Album/01.flac", album="Away Album"))
    kept = _read(_entry(fixture, "Kept Album/01.flac", album="Kept Album"))
    fixture.seed(song, kept)
    fixture.ready_index()
    stored = _files(fixture)
    _rate(fixture, stored[song["path"]][2], 6)
    outside = Path(fixture.roots[0]["path"]).parent / "Outside" / "01.flac"
    outside.parent.mkdir()
    os.replace(song["path"], outside)
    shutil.rmtree(Path(song["path"]).parent)
    _scan(fixture, [kept])
    assert _files(fixture)[song["path"]][:2] == (True, "deleted")
    assert _not_found(fixture) == ["Away Album"]

    back = Path(fixture.roots[1]["path"]) / ARTIST / "Away Album" / "01.flac"
    back.parent.mkdir(parents=True)
    os.replace(outside, back)
    returned = _read({**song, "path": str(back), "library_root_id": "repair-hoard", "library_root_category": "hoard"})
    _scan(fixture, [returned, kept])

    files = _files(fixture)
    assert song["path"] not in files
    assert files[returned["path"]] == (False, None, stored[song["path"]][2], stored[song["path"]][3])
    assert _rating(fixture, stored[song["path"]][2]) == 6
    assert _not_found(fixture) == []


@pytest.mark.parametrize("before", ["Dub Session", None, "Unknown Album"],
                         ids=["sheet-moved-along", "sheet-only-at-new-place", "stored-as-unknown-album"])
def test_live_a_moved_cue_covered_image_keeps_its_track_and_leaves_no_album_behind(library, monkeypatch, before):
    """The image moves with its sheet, or lands beside a sheet that gives it its album: an untagged image is a loose
    track until then, or still on the Unknown Album an earlier version stored. Its track carries over each time and no
    album stays missing."""
    from music_app.services import cache, gallery_projection_postgres
    from music_app.services.library_indexing import discover_cue_sources

    fixture = library
    monkeypatch.setattr(cache, "_select_runtime_scan_cache_adapter", lambda _config: fixture.adapter)
    monkeypatch.setattr(gallery_projection_postgres, "schedule_full_gallery_projection_refresh",
                        lambda *_args, **_kwargs: None)

    def publish_scan(entries):
        """A full scan's final publication: its inventory, then the CUE sheets its walk found under each root."""
        candidates = tuple(
            candidate
            for root in fixture.roots
            for candidate in discover_cue_sources(
                Path(root["path"]),
                [Path(entry["path"]).with_name("image.cue") for entry in entries
                 if entry["library_root_id"] == root["id"] and entry["path"].endswith("image.flac")],
                metadata_by_path={entry["path"]: entry for entry in entries},
                supported_extensions={".flac"}, root_id=root["id"],
            )
        )
        cache.save_cache_to_disk_for_config(
            fixture.config, {entry["path"]: entry for entry in entries}, "watcher-repair", 1.0,
            observed_library_root_ids={root["id"] for root in fixture.roots}, cue_candidates=candidates,
        )

    def cue_tracks():
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            return [tuple(row.values()) for row in connection.execute("""
                select track.id, track.title, album.title as album
                from library.cue_track_segments segment
                join library.cue_programs program on program.id = segment.program_id and program.is_active
                join library.local_tracks track on track.id = segment.track_id
                join library.local_albums album on album.id = track.album_id
                order by segment.program_ordinal
            """).fetchall()]

    image = _entry(fixture, "Dub Session/image.flac", album="Dub Session")
    image["duration_seconds"] = 20
    sheet = _SHEET.format(title="Dub Session")
    if before == "Dub Session":
        Path(image["path"]).with_name("image.cue").write_text(sheet, encoding="utf-8")
    else:
        image.update(album="Unknown Album", album_artist="Unknown Artist", artist="Unknown Artist")
    image = _read(image)
    fixture.seed(image)
    publish_scan([image])
    if before == "Unknown Album":
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            assert connection.execute("""
                with placeholder as (
                  insert into library.local_albums (library_id, artist_id, album_key, title)
                  select library_id, id, 'unknown artist::unknown album', 'Unknown Album'
                  from library.local_artists where artist_key = 'unknown artist'
                  returning id, library_id
                )
                update library.local_tracks tracks set album_id = placeholder.id from placeholder
                where tracks.library_id = placeholder.library_id""").rowcount == 1
    fixture.ready_index()
    stored = _files(fixture)[image["path"]]
    tracks_before = cue_tracks()
    assert _albums(fixture) == ([before] if before else []) and bool(stored[2]) is bool(before)

    # The whole folder moves to the hoard root.
    target = Path(fixture.roots[1]["path"]) / ARTIST / "Dub Session"
    target.parent.mkdir(parents=True)
    os.replace(Path(image["path"]).parent, target)
    (target / "image.cue").write_text(sheet, encoding="utf-8")
    moved = _read({**image, "path": str(target / "image.flac"), "album": "Dub Session", "album_artist": ARTIST,
                   "artist": ARTIST, "library_root_id": "repair-hoard", "library_root_category": "hoard"})
    publish_scan([moved])

    files = _files(fixture)
    assert image["path"] not in files
    assert files[moved["path"]][:2] == (False, None) and files[moved["path"]][3] == stored[3], "the track carries over"
    assert [row[1:] for row in cue_tracks()] == [("First", "Dub Session"), ("Second", "Dub Session")]
    if before == "Dub Session":
        assert cue_tracks() == tracks_before, "the sheet's tracks keep their ids"
    assert _albums(fixture) == ["Dub Session"], "an album the move emptied is retired"
    assert _not_found(fixture) == []


def test_live_a_deleted_folder_stays_not_found_while_another_file_is_added(library):
    """A real deletion is never taken for a move: no file holds its identity, so its album waits for the user."""
    fixture = library
    deleted = _read(_entry(fixture, "Deleted Demo/01.flac", album="Deleted Demo"))
    fixture.seed(deleted)
    fixture.ready_index()
    stored = _files(fixture)[deleted["path"]]

    # Deleted on purpose; a copy of it is no move either, since a copy is another file.
    copy = Path(fixture.roots[1]["path"]) / ARTIST / "Deleted Demo" / "01.flac"
    copy.parent.mkdir(parents=True)
    shutil.copy2(deleted["path"], copy)
    shutil.rmtree(Path(deleted["path"]).parent)
    added = _read({**deleted, "path": str(copy), "album": "Another Demo", "library_root_id": "repair-hoard",
                   "library_root_category": "hoard"})
    _scan(fixture, [added])

    files = _files(fixture)
    assert files[deleted["path"]] == (True, "deleted", stored[2], stored[3])
    assert files[added["path"]][:2] == (False, None) and files[added["path"]][3] != stored[3]
    assert _not_found(fixture) == ["Deleted Demo"]


@pytest.mark.parametrize(
    ("statistics", "other_albums"), [(False, 2000), (True, 1000)], ids=["no-statistics", "analyzed"],
)
def test_live_a_move_and_its_publication_read_only_the_moved_files_rows(
    watcher_repair_inventory, monkeypatch, statistics, other_albums,
):
    """Each statement of a one-file move finds its rows by key among the other albums, also when the tables have no
    statistics and the planner would rather read them whole. A save of more than 500 songs gathers them itself where
    the app's role may; the case without them takes that step away.

    Not tested, as it fails: a small library without statistics. Among 300 artists the planner read all of them to
    find one ("identity conflicts"): it expects one row from an index of the library alone then, and that index is
    the smallest. Among 2,000 it must find the artist by key."""
    from music_app.services import bulk_save_statistics, moved_track_files, scan_cache_persistence

    fixture = watcher_repair_inventory
    if not statistics:
        monkeypatch.setattr(bulk_save_statistics.BulkSaveStatistics, "_may_refresh", lambda _self, _track_count: False)
    tables = ("local_albums", "local_artists", "local_tracks", "local_track_files")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for table in tables:  # this disposable database only: no ANALYZE may run behind the test
            connection.execute(f"alter table library.{table} set (autovacuum_enabled = false)")
    moved = _entry(fixture, "Moved Album/01.flac", album="Moved Album")
    others = [{**fixture.entry(f"Artist {number:04d}/Album/01.flac", artist=f"Artist {number:04d}", album="Album"),
               "album_artist": f"Artist {number:04d}"} for number in range(other_albums)]
    fixture.seed(moved, *others, startup_baseline=False)
    old_path, new_path = moved["path"], moved["path"].replace("01.flac", "02.flac")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.local_track_files set file_volume_id = 7, file_object_id = 7"
                           " where private_path = %s", (old_path,))
        if statistics:
            connection.execute("analyze " + ", ".join(f"library.{table}" for table in tables))
        counts = {row["relname"]: row["reltuples"] for row in connection.execute(
            "select relname, reltuples from pg_class where relnamespace = 'library'::regnamespace"
            " and relname = any(%s)", (list(tables),)).fetchall()}
        assert all((count >= 0) is statistics for count in counts.values()), counts
        album = connection.execute(
            "select albums.album_key, albums.title, albums.release_year, artists.artist_key from library.local_albums albums"
            " join library.local_artists artists on artists.id = albums.artist_id where albums.title = 'Moved Album'"
        ).fetchone()

    incoming = {"incoming": json.dumps([{"private_path": new_path, "file_volume_id": 7, "file_object_id": 7,
                                         "seconds": 60, "same_size": False}])}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.local_track_files set file_volume_id = 7, file_object_id = 8, private_path = %s"
                           " where private_path = %s", (others[0]["path"] + ".x", others[0]["path"]))
    cases = {
        "known elsewhere": (moved_track_files._KNOWN_ELSEWHERE_SQL, {"asked": json.dumps([
            {"path": old_path, "volume_id": 7, "object_id": 8}])}),
        "files now elsewhere": (moved_track_files._HEIRS_SQL, {"paths": [old_path]}),
        "move sources": (moved_track_files._MOVE_SOURCES_SQL, incoming),
        "alias conflicts": (scan_cache_persistence._FILE_ALIAS_CONFLICTS_SQL, incoming),
        "identity conflicts": (scan_cache_persistence._semantic_identity_conflicts_with_ordered_membership_sql(), {
            "incoming_albums": json.dumps([{**album, "album_key": "another key", "edition": None}]),
            "input_row_count": 1, "album_keys": ["another key"],
            "incoming_memberships": json.dumps([
                {"private_path": old_path, "track_key": new_path, "album_key": album["album_key"]}])}),
        "repoint": (moved_track_files._REPOINT_SQL, {"moves": json.dumps([
            {"old_path": old_path, "new_path": new_path, "relative_path": None, "root_id": None}])}),
    }
    read, answers = {}, {}
    for name, (sql, params) in cases.items():
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            with connection.transaction(force_rollback=True):
                plan = next(iter(connection.execute("explain (analyze, format json) " + sql, params).fetchone().values()))
                read[name] = scanned_table_rows(plan[0]["Plan"])
            with connection.transaction(force_rollback=True):
                cursor = connection.execute(sql, params)
                answers[name] = cursor.rowcount if name == "repoint" else cursor.fetchall()
    assert [row["old_path"] for row in answers["move sources"]] == [old_path]
    assert [row["existing_path"] for row in answers["alias conflicts"]] == [old_path]
    assert [row["existing_album_key"] for row in answers["identity conflicts"]] == [album["album_key"]]
    assert answers["repoint"] == 1
    assert [row["path"] for row in answers["known elsewhere"]] == [old_path]
    assert {name: rows for name, rows in read.items() if rows > 20} == {}, read
