"""A catch-up of a whole root hands over only what changed, on a real database.

It handed over every file of the root, so one changed album rebuilt and wrote all of them under the inventory lock.
Handing over everything is the oracle here: after a catch-up, such a pass must find the library as it would leave it.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from music_app.services import foreground_requests, library_reachability, library_roots
from music_app.services.library import build_albums_from_file_cache
from music_app.services.library_watch_host import LibraryWatchHost
from music_app.services.metadata import FILE_METADATA_SCHEMA_VERSION
from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 - the isolated library

_ROOT_ID = "repair-main"


class Library:
    """Files on disk with the tags a reader finds in them, and the catch-up of their root."""

    def __init__(self, fixture, monkeypatch):
        self.fixture = fixture
        fixture.config["IMAGE_EXTENSIONS"] = {".png"}
        self.root = Path(fixture.roots[0]["path"])
        self.tags: dict[str, dict[str, object]] = {}
        self.read: list[str] = []
        self.built: list[int] = []
        self.adapter = PostgresScanCacheAdapter(
            fixture.config, connect=isolatedPostgres._connect, build_albums=self._build_albums)
        monkeypatch.setattr(library_roots, "get_library_roots", lambda _config: [fixture.roots[0]])
        monkeypatch.setattr(library_reachability, "folder_is_readable", lambda path: Path(path).is_dir())
        self.reconciler = TargetedLibraryReconciler(
            fixture.config, repository=self.adapter, root_definitions=fixture.roots,
            metadata_reader=self._read, wait=lambda _seconds: None)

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

    def scan(self) -> None:
        self.fixture.seed(*(self._read(path) for path in self.tags))
        self.catch_up()  # what a first pass still settles is no part of a case
        self.read.clear()

    def catch_up(self) -> None:
        host = LibraryWatchHost(
            SimpleNamespace(
                config=self.fixture.config, logger=logging.getLogger("test-catch-up"), library_state={},
                library_watch_health_service=SimpleNamespace(recovery_publication_guard=lambda _started_at: None)),
            after_commit=None, invalidate_cover_paths=None, scan_in_progress=lambda: False)
        host.targeted_reconciler = self.reconciler
        self.built.clear()
        host.catch_up_library_roots(frozenset({_ROOT_ID}))

    def hand_over_everything(self) -> None:
        result = self.reconciler.reconcile(
            SimpleNamespace(root_id=_ROOT_ID, paths=(self.root,), deleted_paths=(), deleted_subtrees=(self.root,), moves=()),
            reuse_unchanged_entries=True)
        assert result.health == "healthy"

    def rows(self) -> dict[str, list]:
        with isolatedPostgres._connect(self.fixture.setup_url) as connection:
            return {name: [dict(row) for row in connection.execute(sql).fetchall()] for name, sql in {
                "albums": """select albums.album_key, albums.title, albums.release_year, albums.cover_path, artists.name
                    from library.local_albums albums left join library.local_artists artists on artists.id = albums.artist_id
                    order by albums.album_key""",
                "files": """select files.private_path, files.metadata #>> '{scan_cache,file_entry,cover_path}' as cover_path, files.scan_cache_stale, tracks.title, tracks.disc_number,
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
