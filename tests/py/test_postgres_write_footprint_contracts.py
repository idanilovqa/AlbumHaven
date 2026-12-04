"""Row-width and WAL budget of the counted Postgres save, watcher and publication contracts.

Each contract writes to one album it owns while unrelated albums grow from the
small to the calibration library size. The widest row it writes and the WAL it
logs must stay flat (`write_footprint_violations`). The measurement and the
"own isolated database" proof live in `tests/py/postgres_write_footprint.py`;
without that database the contracts fail rather than skip.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import WriteFootprint, write_footprint_violations
from tests.py.postgres_write_footprint import WriteFootprintProbe

SMALL_ALBUMS = 20
# The production-calibration synthetic library's album count.
CALIBRATION_ALBUMS = 14_673
_ALBUMS_PER_FILLER_ARTIST = 4
_ROOT_ID = "footprint-main"


@dataclass(frozen=True)
class Contract:
    name: str
    # The registered interactions whose Postgres writes this contract measures.
    interactions: tuple[str, ...]
    owned_album: str
    run: Callable[["FootprintLibrary"], object]
    prepare: Callable[["FootprintLibrary"], object] | None = None


class FootprintLibrary:
    """A migrated isolated library: owned albums plus a growing set of unrelated ones."""

    def __init__(self, setup_url: str, runtime_url: str, music_root: Path):
        from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

        self.setup_url, self.runtime_url = setup_url, runtime_url
        self.root = {"id": _ROOT_ID, "path": str(music_root), "layout_mode": "artist", "category": "main_library_roots"}
        self.config = {
            "ALBUM_HAVEN_APP_DATABASE_URL": runtime_url, "MUSIC_DIR": str(music_root), "APP_NAME": "Album Haven",
            "SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": {".jpg"},
        }
        self.adapter = PostgresScanCacheAdapter(self.config, connect=isolatedPostgres._connect)
        self.file_cache: dict[str, dict[str, object]] = {}
        self.fillers = 0
        self.edits = 0

    def entry(self, artist: str, album: str, number: int = 1, *, on_disk: bool = False) -> dict[str, object]:
        path = Path(self.root["path"]) / artist / album / f"{number:02d}.flac"
        if on_disk:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"media fixture")
        return {
            "path": str(path), "mtime": 1_720_000_000.0, "size": 13, "album": album, "album_artist": artist,
            "artist": artist, "title": f"Track {number:02d}", "track_number": number, "disc_number": 1,
            "duration_seconds": 60, "year": 2026, "edition": "", "album_rating": 0,
            "library_root_id": _ROOT_ID, "library_root_category": "main_library", "exception_type": None,
        }

    def owned_paths(self, album: str) -> list[str]:
        return sorted(path for path, entry in self.file_cache.items() if entry.get("footprint_owner") == album)

    def add_owned_album(self, album: str) -> None:
        for number in (1, 2):
            item = self.entry("Footprint Owner", album, number, on_disk=True)
            item["footprint_owner"] = album
            self.file_cache[item["path"]] = item

    def grow_to(self, albums: int) -> None:
        while self.fillers < albums:
            index = self.fillers
            artist = f"Filler Artist {index // _ALBUMS_PER_FILLER_ARTIST:05d}"
            item = self.entry(artist, f"Filler Album {index:05d}")
            self.file_cache[item["path"]] = item
            self.fillers += 1
        self.save_snapshot()

    def save_snapshot(self) -> object:
        return self.adapter.save_snapshot(
            {path: _persisted(entry) for path, entry in self.file_cache.items()},
            "write-footprint", time.time(), observed_library_root_ids={_ROOT_ID},
        )

    def next_edit(self) -> int:
        self.edits += 1
        return self.edits

    def retitled(self, album: str) -> dict[str, dict[str, object]]:
        """The owned album's first track with a new title, also kept in the file cache."""
        path = self.owned_paths(album)[0]
        self.file_cache[path] = {**self.file_cache[path], "title": f"Edit {self.next_edit():06d}"}
        return {path: _persisted(self.file_cache[path])}


def _persisted(entry: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in entry.items() if key != "footprint_owner"}


def _save_snapshot(library: FootprintLibrary) -> object:
    library.retitled("Snapshot Album")
    return library.save_snapshot()


def _edit_tags_save(library: FootprintLibrary) -> object:
    from music_app.services import cache

    return cache.save_cache_updates_to_disk_for_config(library.config, library.retitled("Edit Tags Album"))


def _structural_save(library: FootprintLibrary) -> object:
    paths = library.owned_paths("Structural Album")
    previous = {path: _persisted(library.file_cache[path]) for path in paths}
    current = str(previous[paths[0]]["album"])
    renamed = "Structural Album Renamed" if current == "Structural Album" else "Structural Album"
    updated = {path: {**entry, "album": renamed} for path, entry in previous.items()}
    result = library.adapter.persist_structural_tag_edit(
        changed_paths=set(paths), previous_file_entries=previous, updated_file_entries=updated,
        changed_field_names={"album"},
    )
    for path in paths:
        library.file_cache[path] = {**library.file_cache[path], "album": renamed}
    return result


def _watcher_pass(library: FootprintLibrary) -> object:
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    changed = library.retitled("Watcher Album")
    return TargetedLibraryReconciler(
        library.config, repository=library.adapter, root_definitions=[library.root],
        metadata_reader=lambda path: dict(changed[str(path)]), wait=lambda _seconds: None,
    ).reconcile(SimpleNamespace(
        root_id=_ROOT_ID, paths=tuple(Path(path) for path in changed),
        deleted_paths=(), deleted_subtrees=(), moves=(),
    ))


def _cover_selection_save(library: FootprintLibrary) -> object:
    paths = library.owned_paths("Cover Album")
    edit = library.next_edit()
    cover = Path(paths[0]).with_name(f"cover-{edit % 2}.jpg")
    cover.write_bytes(b"cover fixture")
    return library.adapter.persist_cover_selection(
        track_paths=set(paths), selected_cover_path=cover, cover_revision=f"cover-{edit:06d}",
        cover_selection_origin="user", local_cover_width=1200, local_cover_height=1200,
    )


def _gallery_publication_prepare(library: FootprintLibrary) -> object:
    return _edit_tags_save_of(library, "Gallery Album")


def _edit_tags_save_of(library: FootprintLibrary, album: str) -> object:
    from music_app.services import cache

    return cache.save_cache_updates_to_disk_for_config(library.config, library.retitled(album))


def _gallery_publication(library: FootprintLibrary) -> object:
    from music_app.services.gallery_projection_postgres import ensure_gallery_projection_ready

    return ensure_gallery_projection_ready(library.config, connect=isolatedPostgres._connect)


CONTRACTS = {
    "save_snapshot": Contract(
        "scan publication save_snapshot",
        ("py:services/state.py#refresh_library_for_state", "py:services/state.py#_hydrate_library_state_worker",
         "py:services/state.py#refresh_relation_views_for_state"),
        "Snapshot Album", _save_snapshot,
    ),
    "edit_tags_save": Contract(
        "Edit Tags save (save_cache_updates_to_disk_for_config)",
        ("py:services/cache.py#save_cache_updates_to_disk_for_config",
         "py:routes/api_wave_a_asgi_routes.py#utilities_edit_tags"),
        "Edit Tags Album", _edit_tags_save,
    ),
    "structural_save": Contract(
        "structural tag save (persist_structural_tag_edit)",
        ("py:services/save_tasks.py#finalize_structural_tag_edit_save_task",),
        "Structural Album", _structural_save,
    ),
    "watcher_pass": Contract(
        "watcher pass (TargetedLibraryReconciler.reconcile)",
        ("py:services/targeted_library_reconciliation.py#TargetedLibraryReconciler.reconcile",),
        "Watcher Album", _watcher_pass,
    ),
    "cover_selection_save": Contract(
        "cover selection save (persist_cover_selection)",
        ("py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_local_select",
         "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_save_remote"),
        "Cover Album", _cover_selection_save,
    ),
    "gallery_publication": Contract(
        "gallery projection publication after a save (ensure_gallery_projection_ready)",
        ("py:services/gallery_projection_postgres.py#ensure_gallery_projection_ready",
         "py:services/gallery_projection_postgres.py#publish_gallery_projection"),
        "Gallery Album", _gallery_publication, prepare=_gallery_publication_prepare,
    ),
}


def _isolated_urls() -> tuple[str, str]:
    """The contract's own isolated database, or a failure (never a skip)."""
    if not (os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV) and os.environ.get(isolatedPostgres.RUNTIME_DATABASE_ENV)):
        pytest.fail(
            "Write-footprint contracts measure WAL and need their own isolated Postgres database: set "
            f"{isolatedPostgres.SETUP_DATABASE_ENV} and {isolatedPostgres.RUNTIME_DATABASE_ENV}.",
            pytrace=False,
        )
    return isolatedPostgres.resolve_isolated_database_urls()


@pytest.fixture(scope="module")
def write_footprints(tmp_path_factory):
    """Measures every contract at the small size, grows the unrelated albums to the
    calibration size, and measures every contract again."""
    from music_app.services import cache, gallery_projection_postgres
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore

    setup_url, runtime_url = _isolated_urls()
    with isolatedPostgres._connect(setup_url) as connection:
        isolatedPostgres._assert_connected_role(connection, isolatedPostgres.SETUP_ROLE)
        connection.execute("drop schema if exists app, integration, library, ops cascade")
        connection.commit()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    probe = WriteFootprintProbe(setup_url, runtime_url)
    library = FootprintLibrary(setup_url, runtime_url, tmp_path_factory.mktemp("footprint") / "Music")
    patches = pytest.MonkeyPatch()
    results: dict[str, dict[str, WriteFootprint] | BaseException] = {key: {} for key in CONTRACTS}
    try:
        PostgresLibraryRootSettingsStore(library.config).save_settings(
            {"main_library_roots": [library.root], "hoarding_library_roots": [], "new_arrivals_roots": []}
        )
        patches.setattr(cache, "_select_runtime_scan_cache_adapter", lambda _config: library.adapter)
        # The queued refresh is the gallery publication contract's own window.
        patches.setattr(gallery_projection_postgres, "schedule_gallery_projection_refresh", lambda *_a, **_k: None)
        for contract in CONTRACTS.values():
            library.add_owned_album(contract.owned_album)
        probe.install()
        for size in (SMALL_ALBUMS, CALIBRATION_ALBUMS):
            library.grow_to(size)
            for key, contract in CONTRACTS.items():
                if isinstance(results[key], BaseException):
                    continue
                try:
                    results[key][size] = probe.measure_settled(
                        lambda contract=contract: contract.run(library),
                        prepare=None if contract.prepare is None else (lambda contract=contract: contract.prepare(library)),
                    )
                except Exception as error:  # reported by that contract's own test
                    results[key] = error
        yield results
    finally:
        patches.undo()
        probe.uninstall()
        isolatedPostgres.reset_application_tables(setup_url)


@pytest.mark.parametrize("key", sorted(CONTRACTS))
def test_postgres_write_footprint_stays_flat_as_unrelated_albums_grow(write_footprints, key):
    contract = CONTRACTS[key]
    measured = write_footprints[key]
    if isinstance(measured, BaseException):
        raise measured
    small, large = measured[SMALL_ALBUMS], measured[CALIBRATION_ALBUMS]
    print(f"{key}: small={small} large={large}")
    violations = write_footprint_violations(
        contract.name, small=SMALL_ALBUMS, large=CALIBRATION_ALBUMS, small_footprint=small, large_footprint=large,
    )
    assert not violations, "\n".join(violations)


def test_every_write_footprint_contract_names_registered_interactions():
    from tests.py.bounded_interactions import _checked_in_entries

    registered = _checked_in_entries()
    missing = {
        key: [interaction for interaction in contract.interactions if interaction not in registered]
        for key, contract in CONTRACTS.items()
    }
    assert not any(missing.values()), missing
