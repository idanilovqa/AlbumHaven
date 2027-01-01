"""A catch-up of a whole root hands over only what changed, on a real database.

It handed over every file of the root, so one changed album rebuilt and wrote all of them under the inventory lock.
Handing over everything is the oracle here: after a catch-up, such a pass must find the library as it would leave it.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, wait as futures_wait
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from music_app.services import (
    cache, foreground_requests, library_reachability, library_roots, postgres_connections, save_tasks,
)
from music_app.services.cache import persist_cover_selection_in_shared_transaction
from music_app.services.cover_workflow import cover_revision_for_path
from music_app.services.library import build_albums_from_file_cache
from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
from music_app.services.library_watch_health import (
    LibraryWatchHealthProblem, LibraryWatchHealthService, PostgresLibraryWatchHealthStore,
)
from music_app.services.library_watch_host import LibraryWatchHost
from music_app.services.metadata import FILE_METADATA_SCHEMA_VERSION
from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter, shared_scan_cache_connection
from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler
from music_app.services.targeted_reconciliation_scheduler import LibraryCatchUpRootsFailedError
from tests.e2e.support import isolatedPostgres
from tests.py import test_edits_always_save_postgres as tests_of_saves
from tests.py.test_catch_up_file_reservation import reserving_to_read
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 - the isolated library

_ROOT_ID = "repair-main"


class Library:
    """Files on disk with the tags a reader finds in them, and the catch-up of their root."""

    def __init__(self, fixture, monkeypatch):
        self.fixture = fixture
        fixture.config["IMAGE_EXTENSIONS"] = {".png"}
        self.root, self.root_id = Path(fixture.roots[0]["path"]), _ROOT_ID
        self.health_store = PostgresLibraryWatchHealthStore(fixture.config, connect=isolatedPostgres._connect)
        self.health = LibraryWatchHealthService(self.health_store)
        self.tags: dict[str, dict[str, object]] = {}
        self.read: list[str] = []
        self.built: list[int] = []
        self.adapter = PostgresScanCacheAdapter(
            fixture.config, connect=isolatedPostgres._connect, build_albums=self._build_albums)
        monkeypatch.setattr(library_roots, "get_library_roots", lambda _config: [fixture.roots[0]])
        monkeypatch.setattr(library_reachability, "folder_is_readable", lambda path: Path(path).is_dir())
        monkeypatch.setattr(save_tasks, "_media_write_database_url", fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"])
        self.before_reserving = lambda: None
        self.reconciler = TargetedLibraryReconciler(
            fixture.config, repository=self.adapter, root_definitions=fixture.roots,
            metadata_reader=self._read, wait=lambda _seconds: None, reservation_acquirer=self._reserve)

    def _reserve(self, keys):
        if not reserving_to_read():
            self.before_reserving()
        return save_tasks.acquire_structural_tag_edit_reservation(keys, caller="watcher")

    def _build_albums(self, entries, *args, **kwargs):
        self.built.append(len(entries))
        return build_albums_from_file_cache(entries, *args, **kwargs)

    def _read(self, path):
        self.read.append(str(path))
        stat = Path(path).stat()
        return {**self.tags[str(path)], "mtime": stat.st_mtime, "size": stat.st_size}

    def add(self, relative: str, **tags) -> str:
        entry = {**self.fixture.entry(relative), "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION,
                 "release_date": None, "compilation_tag": None, **tags}
        self.tags[entry["path"]] = entry
        return entry["path"]

    def picture(self, relative: str, color: str = "red") -> str:
        path = self.root / relative
        Image.new("RGB", (600, 600), color).save(path)
        return str(path)

    def retag(self, path: str, **tags) -> None:
        self.tags[path].update(tags)
        Path(path).write_bytes(Path(path).read_bytes() + b" retagged")

    def save_title(self, path: str, title: str) -> None:
        """One track's title, as a tag save does it: reserve, write the file, publish, release."""
        album = f"{self.tags[path]['album_artist']}::{self.tags[path]['album']}".casefold()
        with foreground_requests.foreground_request():
            reservation = save_tasks.acquire_structural_tag_edit_reservation(
                save_tasks.structural_tag_edit_resource_keys(album, {path}), caller="tag_edit")
            try:
                self.save_reserved(path, title)
            finally:
                reservation.release()

    def save_reserved(self, path: str, title: str) -> None:
        previous = self.adapter.load_file_entries({path})
        self.retag(path, title=title)
        stat = Path(path).stat()
        cache.persist_structural_tag_edit_for_config(
            self.fixture.config, changed_paths={path}, previous_file_entries=previous,
            updated_file_entries={path: {**previous[path], "title": title, "mtime": stat.st_mtime, "size": stat.st_size}},
            changed_field_names={"title"})

    def scan(self) -> None:
        self.fixture.seed(*(self._read(path) for path in self.tags))
        self.catch_up()  # what a first pass still settles is no part of a case
        self.read.clear()

    def catch_up(self) -> None:
        host = LibraryWatchHost(
            SimpleNamespace(
                config=self.fixture.config, logger=logging.getLogger("test-catch-up"), library_state={},
                library_watch_health_service=self.health),
            after_commit=None, invalidate_cover_paths=None, scan_in_progress=lambda: False)
        host.targeted_reconciler = self.reconciler
        self.built.clear()
        host.catch_up_library_roots(frozenset({self.root_id}))

    def hand_over_everything(self) -> None:
        result = self.reconciler.reconcile(
            SimpleNamespace(root_id=_ROOT_ID, paths=(self.root,), deleted_paths=(), deleted_subtrees=(self.root,), moves=()),
            reuse_unchanged_entries=True)
        assert result.health == "healthy"

    def rows(self) -> dict[str, list]:
        with isolatedPostgres._connect(self.fixture.setup_url) as connection:
            return {name: [dict(row) for row in connection.execute(sql).fetchall()] for name, sql in {
                "albums": """select albums.album_key, albums.title, albums.release_year, albums.cover_path,
                      albums.metadata ->> 'cover_revision' as cover_revision, artists.name
                    from library.local_albums albums left join library.local_artists artists on artists.id = albums.artist_id
                    order by albums.album_key""",
                "files": """select files.private_path, files.metadata #>> '{scan_cache,file_entry,cover_path}' as cover_path,
                      files.metadata #>> '{scan_cache,file_entry,cover_revision}' as cover_revision, files.scan_cache_stale, tracks.title, tracks.disc_number,
                      albums.album_key, files.metadata #>> '{scan_cache,missing_reason}' as missing_reason
                    from library.local_track_files files join library.local_tracks tracks on tracks.id = files.track_id
                    left join library.local_albums albums on albums.id = tracks.album_id order by files.private_path""",
            }.items()}

    def revision(self) -> int:
        with isolatedPostgres._connect(self.fixture.setup_url) as connection:
            return connection.execute("""select coalesce((metadata ->> 'inventory_mutation_revision')::bigint, 0) as revision
                from library.libraries where name = 'Local Library'""").fetchone()["revision"]


@pytest.fixture
def library(watcher_repair_inventory, monkeypatch):  # noqa: F811
    return Library(watcher_repair_inventory, monkeypatch)


def _picture_the_shared_folders(library):
    """A cover beside one disc only, and one image in a folder of two albums."""
    library.picture("Owner/Two Discs/Disc 1/cover.png")
    library.picture("Owner/Shared/cover.png", "green")


def _change_disc_two(library, paths):
    library.retag(paths["disc two"], title="Changed On Disc Two")


def _move_one_file_into_another_album(library, paths):
    library.retag(paths["shared b"], album="Shared A")


def _change_one_of_two_albums_in_a_folder(library, paths):
    library.retag(paths["shared a"], title="Changed In A Shared Folder")


def _delete_an_album(library, paths):
    Path(paths["gone"]).unlink()
    Path(paths["gone"]).parent.rmdir()


def _delete_one_disc(library, paths):
    Path(paths["disc two"]).unlink()


def _move_an_album(library, paths):
    source = Path(paths["gone"])
    target = source.parent.with_name("Moved Elsewhere") / source.name
    target.parent.mkdir()
    source.rename(target)
    library.tags[str(target)] = {**library.tags.pop(str(source)), "path": str(target)}


def _add_a_cover(library, paths):
    library.picture(str(Path(paths["other"]).with_name("cover.png").relative_to(library.root)))


def _replace_a_cover(library, _paths):
    library.picture("Owner/Two Discs/Disc 1/cover.png", "blue")


def _delete_a_cover(library, _paths):
    (library.root / "Owner/Two Discs/Disc 1/cover.png").unlink()


def _add_an_album(library, _paths):
    library.add("Owner/Added/01.flac", album="Added")


@pytest.mark.parametrize("change", [
    _change_disc_two, _move_one_file_into_another_album, _change_one_of_two_albums_in_a_folder, _delete_an_album,
    _delete_one_disc, _move_an_album, _add_an_album, _add_a_cover, _replace_a_cover, _delete_a_cover,
], ids=lambda change: change.__name__.strip("_"))
def test_a_catch_up_leaves_the_library_as_handing_over_everything_would(library, change):
    paths = {
        "disc one": library.add("Owner/Two Discs/Disc 1/01.flac", album="Two Discs", disc_number=1),
        "disc two": library.add("Owner/Two Discs/Disc 2/01.flac", album="Two Discs", disc_number=2),
        "shared a": library.add("Owner/Shared/01.flac", album="Shared A"),
        "shared b": library.add("Owner/Shared/02.flac", album="Shared B"),
        "gone": library.add("Owner/Gone/01.flac", album="Gone"),
        "other": library.add("Owner/Other/01.flac", album="Other"),
    }
    _picture_the_shared_folders(library)
    library.scan()
    before = library.rows()

    change(library, paths)
    library.catch_up()

    after = library.rows()
    assert after != before, "the change did not reach the library"
    library.hand_over_everything()
    assert library.rows() == after


def test_a_file_that_returns_is_found_again(library):
    path = library.add("Owner/Returns/01.flac", album="Returns")
    library.add("Owner/Other/01.flac", album="Other")
    library.scan()
    before = library.rows()
    content = Path(path).read_bytes()
    Path(path).unlink()
    library.catch_up()
    missing = {row["private_path"]: row["missing_reason"] for row in library.rows()["files"] if row["scan_cache_stale"]}
    assert missing == {path: "deleted"}

    # Missing for the same reason: its album is not published again.
    revision = library.revision()
    library.catch_up()
    assert library.revision() == revision
    assert library.built == []

    Path(path).write_bytes(content)
    library.catch_up()
    assert [row["private_path"] for row in library.rows()["files"] if row["scan_cache_stale"]] == []
    assert library.rows()["albums"] == before["albums"]


@pytest.fixture
def arrivals(library, tmp_path, monkeypatch):
    """The library's root is a New Arrivals root: an album there leaves no trace once its files are deleted, unless
    the user touched it."""
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore

    root = {"id": "repair-arrivals", "path": str(tmp_path / "New Arrivals"), "category": "new_arrivals_roots"}
    Path(root["path"]).mkdir()
    main, hoard = library.fixture.roots
    PostgresLibraryRootSettingsStore(library.fixture.config).save_settings({
        "main_library_roots": [main], "hoarding_library_roots": [hoard], "new_arrivals_roots": [root]})
    library.fixture.roots.append(root)
    library.reconciler.replace_roots(library.fixture.roots)
    library.root, library.root_id = Path(root["path"]), root["id"]
    monkeypatch.setattr(library_roots, "get_library_roots", lambda _config: [root])

    def add(relative, **tags):
        source = Path(library.add(relative, **tags))
        path = library.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        source.replace(path)
        library.tags[str(path)] = {**library.tags.pop(str(source)), "path": str(path), "library_root_id": root["id"],
                                   "library_root_category": "new_arrivals"}
        return str(path)

    library.add_arrival = add
    return library


def test_a_deleted_arrival_the_warning_kept_is_removed_by_the_next_catch_up(arrivals):
    """A catch-up mostly runs because of a warning, and the removal refuses while one stands."""
    gone = arrivals.add_arrival("Owner/By Mistake/01.flac", album="By Mistake")
    touched = arrivals.add_arrival("Owner/Kept/01.flac", album="Kept")
    stays = arrivals.add_arrival("Owner/Stays/01.flac", album="Stays")
    arrivals.scan()
    with isolatedPostgres._connect(arrivals.fixture.setup_url) as connection:
        connection.execute("""insert into library.ignored_versions (library_id, version_key)
                              select library_id, album_key from library.local_albums
                              where album_key = 'owner::kept'""")
    for path in (gone, touched):
        Path(path).unlink()
    long_ago = "2026-01-01T10:00:00+00:00"
    arrivals.health_store.upsert(LibraryWatchHealthProblem(arrivals.root_id, "overflow", long_ago, "warning", long_ago))
    arrivals.catch_up()
    marked = {row["private_path"]: row["missing_reason"] for row in arrivals.rows()["files"] if row["scan_cache_stale"]}
    assert marked == {gone: "deleted", touched: "deleted"}

    arrivals.health.clear_after_reconciliation(
        observed_root_ids={arrivals.root_id}, reconciliation_started_at=datetime.now(timezone.utc).isoformat())
    assert arrivals.health.load_problems() == []
    arrivals.catch_up()

    assert {row["private_path"] for row in arrivals.rows()["files"]} == {touched, stays}
    assert {row["album_key"] for row in arrivals.rows()["albums"]} == {"owner::kept", "owner::stays"}
    # What stays missing is not published again.
    revision = arrivals.revision()
    arrivals.catch_up()
    assert (arrivals.revision(), arrivals.built) == (revision, [])


def test_an_unreachable_root_removes_nothing(arrivals):
    paths = {arrivals.add_arrival(f"Owner/Album {number}/01.flac", album=f"Album {number}") for number in range(2)}
    arrivals.scan()
    away = arrivals.root.with_name("Unplugged")
    arrivals.root.rename(away)
    for _pass in range(2):
        with pytest.raises(LibraryCatchUpRootsFailedError):
            arrivals.catch_up()
    assert {row["private_path"]: row["missing_reason"] for row in arrivals.rows()["files"]} == dict.fromkeys(
        paths, "unreachable")

    away.rename(arrivals.root)
    arrivals.catch_up()
    assert [row["scan_cache_stale"] for row in arrivals.rows()["files"]] == [False, False]


def test_a_placeholder_album_its_track_leaves_is_retired(library):
    path = library.add("Owner/Tagged Later/01.flac", album="Tagged Later")
    library.add("Owner/Other/01.flac", album="Other")
    library.scan()
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        connection.execute("""with placeholder as (
            insert into library.local_albums (library_id, artist_id, album_key, title)
            select library_id, artist_id, 'owner::', '' from library.local_albums where album_key = 'owner::tagged later'
            returning id)
          update library.local_tracks set album_id = placeholder.id from placeholder where local_tracks.id = (
            select track_id from library.local_track_files where private_path = %s)""", (path,))
    library.retag(path, title="Tagged")
    library.catch_up()
    assert {row["private_path"]: row["album_key"] for row in library.rows()["files"]}[path] == "owner::tagged later"
    assert {row["album_key"] for row in library.rows()["albums"]} == {"owner::tagged later", "owner::other"}


def test_a_file_that_comes_back_before_the_publication_stays(library, monkeypatch):
    """Decided as gone before the lock, on disk again when the publication holds it."""
    back = library.add("Owner/Comes Back/01.flac", album="Comes Back")
    gone = library.add("Owner/Stays Gone/01.flac", album="Stays Gone")
    library.scan()
    content = Path(back).read_bytes()
    Path(back).unlink()
    Path(gone).unlink()
    take_lock = isolatedPostgres._connect

    def connect_for_the_publication(url):
        connection = take_lock(url)
        execute = connection.execute

        def returning(sql, *args, **kwargs):
            if "local-inventory-publication" in str(sql):
                Path(back).write_bytes(content)
            return execute(sql, *args, **kwargs)

        connection.execute = returning
        return connection

    monkeypatch.setattr(library.adapter, "_connect", connect_for_the_publication)
    library.catch_up()

    assert Path(back).exists(), "the publication's lock was never taken"
    assert {row["private_path"] for row in library.rows()["files"] if row["scan_cache_stale"]} == {gone}


@pytest.mark.parametrize("when", ["before the reservation", "before the publication"])
@pytest.mark.parametrize("retagged", [False, True], ids=["album unchanged", "album retagged outside"])
@pytest.mark.parametrize("origin", ["automatic", "user"])
def test_a_cover_saved_while_a_catch_up_read_stays(library, monkeypatch, origin, retagged, when):
    """The catch-up had read the older cover, and handed the album over: always at first, then if it had changed."""
    tests_of_saves._hold_background_owners(monkeypatch)
    track = library.add("Owner/Album/01.flac", album="Album")
    changed = library.add("Owner/Changed/01.flac", album="Changed")
    library.picture("Owner/Album/cover.png")
    library.scan()
    library.retag(changed, title="Changed Outside")
    if retagged:
        library.retag(track, title="Retagged Outside")
    publish, saved = library.adapter.persist_targeted_inventory_mutation, []

    def save_a_cover():
        found = Path(library.picture("Owner/Album/found.png", "blue"))
        options = {"cover_revision": cover_revision_for_path(found), "cover_selection_origin": origin,
                   "local_cover_width": 600, "local_cover_height": 600}
        if origin == "user":
            cache.persist_cover_selection_for_tracks_for_config(
                library.fixture.config, {track}, found, explicit_selection=True, **options)
        else:
            with shared_scan_cache_connection(library.fixture.config):
                persist_cover_selection_in_shared_transaction(
                    library.fixture.config, {track}, found, automatic_file_write=True, reject_if_user_controlled=True,
                    **options)
        saved.append(_covers(library, "Album", track))

    def save_a_cover_then_publish(**mutation):
        save_a_cover()
        return publish(**mutation)

    if when == "before the reservation":
        library.before_reserving = save_a_cover
    else:
        monkeypatch.setattr(library.adapter, "persist_targeted_inventory_mutation", save_a_cover_then_publish)
    try:
        library.catch_up()
    finally:
        postgres_connections.close_pools()

    assert [Path(cover).name for cover, _revision in saved[0]] == ["found.png", "found.png"]
    assert _covers(library, "Album", track) == saved[0]
    titles = {row["title"] for row in library.rows()["files"]}
    assert "Changed Outside" in titles and ("Retagged Outside" in titles) == retagged


def _titles(library):
    return {row["private_path"]: row["title"] for row in library.rows()["files"]}


def test_a_tag_save_of_another_album_does_not_wait_for_a_catch_up(library, monkeypatch):
    """The catch-up held every file of the root until it had published, so this save waited for its end."""
    tests_of_saves._hold_background_owners(monkeypatch)
    changed = library.add("Owner/Changed/01.flac", album="Changed")
    other = library.add("Owner/Other/01.flac", album="Other")
    library.scan()
    library.retag(changed, title="Changed Outside")
    publish, saves = library.adapter.persist_targeted_inventory_mutation, []

    def save_then_publish(**mutation):
        saves.append(background.submit(library.save_title, other, "Saved By The User"))
        ended, _running = futures_wait(saves, timeout=30)
        saves.append(bool(ended))
        return publish(**mutation)

    monkeypatch.setattr(library.adapter, "persist_targeted_inventory_mutation", save_then_publish)
    try:
        with ThreadPoolExecutor(1) as background:
            library.catch_up()
            saves[0].result()
        assert saves[1], "the save waited for the catch-up"
        assert _titles(library) == {changed: "Changed Outside", other: "Saved By The User"}
        library.catch_up()
        assert _titles(library) == {changed: "Changed Outside", other: "Saved By The User"}
    finally:
        postgres_connections.close_pools()


def test_a_tag_save_in_an_album_the_catch_up_will_publish_is_kept(library, monkeypatch):
    """Saved after the catch-up read the album and before it held its files."""
    tests_of_saves._hold_background_owners(monkeypatch)
    saved = library.add("Owner/Album/01.flac", album="Album")
    beside = library.add("Owner/Album/02.flac", album="Album", track_number=2)
    library.scan()
    for path in (saved, beside):
        library.retag(path, title="Changed Outside")

    def save_once():
        library.before_reserving = lambda: None
        library.save_title(saved, "Saved By The User")

    library.before_reserving = save_once
    try:
        library.catch_up()
        assert _titles(library) == {saved: "Saved By The User", beside: "Changed Outside"}
    finally:
        postgres_connections.close_pools()


def test_a_save_and_a_catch_up_of_the_same_two_albums_both_end(library, monkeypatch):
    """Each asks for all its files at once and holds none while it waits, and the catch-up gives a folder back before
    it asks for the next: so neither can hold what the other waits for."""
    tests_of_saves._hold_background_owners(monkeypatch)
    first = library.add("Owner/One/01.flac", album="One")
    second = library.add("Owner/Two/01.flac", album="Two")
    library.scan()
    for path in (first, second):
        library.retag(path, title="Changed Outside")
    keys = save_tasks.structural_tag_edit_resource_keys(None, {first, second})
    read, saves = library.reconciler._metadata_reader, []

    def save_both():
        """The files of both albums, held at once, beginning with the one the catch-up reads last."""
        reservation = save_tasks.acquire_structural_tag_edit_reservation(keys, caller="tag_edit")
        try:
            for path in (second, first):
                library.save_reserved(path, "Saved By The User")
        finally:
            reservation.release()

    def read_and_save(path):
        # The catch-up holds the first album here, and the save asks for both.
        if not saves:
            saves.append(background.submit(save_both))
            futures_wait(saves, timeout=1)
        return read(path)

    library.reconciler._metadata_reader = read_and_save
    try:
        with ThreadPoolExecutor(2) as background:
            catching_up = background.submit(library.catch_up)
            ended, running = futures_wait([catching_up], timeout=60)
            assert not running
            catching_up.result()
            saves[0].result(timeout=60)
        assert _titles(library) == {first: "Saved By The User", second: "Saved By The User"}
    finally:
        postgres_connections.close_pools()


def test_a_save_in_one_of_two_albums_of_a_folder_leaves_both_as_handing_over_everything_would(library, monkeypatch):
    tests_of_saves._hold_background_owners(monkeypatch)
    changed = library.add("Owner/Shared/01.flac", album="Shared A")
    saved = library.add("Owner/Shared/02.flac", album="Shared B")
    library.picture("Owner/Shared/cover.png", "green")
    library.scan()
    library.retag(changed, title="Changed Outside")

    def save_once():
        library.before_reserving = lambda: None
        library.save_title(saved, "Saved By The User")

    library.before_reserving = save_once
    try:
        library.catch_up()
        after = library.rows()
        assert _titles(library) == {changed: "Changed Outside", saved: "Saved By The User"}
        library.hand_over_everything()
        assert library.rows() == after
    finally:
        postgres_connections.close_pools()


def _covers(library, album, track):
    """The cover and its revision on the album's row and on its track, as the app reads it."""
    entries = PostgresLibraryBrowseRepository(library.fixture.config).build_track_file_entries_by_paths({track})
    return [(row["cover_path"], row["cover_revision"]) for row in (
        *(row for row in library.rows()["albums"] if row["title"] == album), entries[track])]


def test_a_renamed_song_that_is_still_locked_stays_with_its_albums_rating(library):
    """Its old name was published as missing while its new file could not be read."""
    old = library.add("Owner/Renamed/01.flac", album="Renamed")
    library.scan()
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        connection.execute("""insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
            select owner.account_id, album.library_id, album.album_key, 8, 'explicit_import'
            from app.bootstrap_owners owner, library.local_albums album where album.album_key = 'owner::renamed'""")
    before = library.rows()
    new = str(Path(old).with_name("01 New Name.flac"))
    Path(old).rename(new)
    library.tags[new] = {**library.tags.pop(old), "path": new}
    read = library.reconciler._metadata_reader

    def locked(_path):
        raise PermissionError("in use")

    library.reconciler._metadata_reader = locked
    with pytest.raises(LibraryCatchUpRootsFailedError):
        library.catch_up()
    assert library.rows() == before

    library.reconciler._metadata_reader = read
    library.catch_up()

    assert [(row["private_path"], row["scan_cache_stale"], row["album_key"]) for row in library.rows()["files"]] == sorted(
        [(old, True, "owner::renamed"), (new, False, "owner::renamed")])
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        assert [tuple(row.values()) for row in connection.execute("select album_key, rating from app.album_ratings")] == [
            ("owner::renamed", 8)]


def test_a_catch_up_with_nothing_changed_publishes_nothing(library):
    for number in range(4):
        library.add(f"Owner/Album {number}/01.flac", album=f"Album {number}")
    for name in ("A", "B"):
        library.add(f"Owner/Shared/{name}.flac", album=f"Shared {name}")
        library.add(f"Owner/Two Discs/Disc {1 if name == 'A' else 2}/01.flac", album="Two Discs",
                    disc_number=1 if name == "A" else 2)
    library.picture("Owner/Album 0/cover.png", "blue")
    _picture_the_shared_folders(library)
    library.scan()
    before, revision = library.rows(), library.revision()

    library.catch_up()

    assert library.built == []
    assert library.read == []
    assert (library.rows(), library.revision()) == (before, revision)


@pytest.mark.parametrize("change", ["changed", "deleted"])
def test_the_albums_built_under_the_lock_do_not_grow_with_the_root(library, change):
    built = []
    for albums in (5, 40):
        paths = [library.add(f"Owner/Album {number:03d}/{track:02d}.flac", album=f"Album {number:03d}", track_number=track)
                 for number in range(albums) for track in (1, 2)]
        library.scan()
        if change == "changed":
            library.retag(paths[0], title=f"Changed Among {albums}")
        else:
            Path(paths[0]).unlink()
            library.tags.pop(paths[0])
        library.catch_up()
        built.append(list(library.built))
    assert built[0] == built[1]
    assert max(built[0]) <= 2, built


def test_the_build_under_the_lock_does_not_step_aside_for_a_request_that_waits_for_it(library):
    for number in range(2):
        library.add(f"Owner/Album {number}/01.flac", album=f"Album {number}")
    library.scan()
    library.retag(next(iter(library.tags)), title="Changed")
    waited = []
    build = library.adapter._build_albums

    def build_beside_a_request(*args, **kwargs):
        waited.append(foreground_requests.step_aside(max_wait_seconds=0.3))
        return build(*args, **kwargs)

    library.adapter._build_albums = build_beside_a_request
    with ThreadPoolExecutor(1) as background, foreground_requests.foreground_request():
        background.submit(library.catch_up).result()
        # The same thread steps aside again once the lock is free.
        assert background.submit(foreground_requests.step_aside, 0.1).result() >= 0.08
    assert waited and set(waited) == {0.0}
