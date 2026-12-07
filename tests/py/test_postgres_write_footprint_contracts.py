"""Row-width, WAL, catalog-write and read budget of the counted Postgres save,
watcher and publication contracts (`write_footprint_violations`).

Each contract writes to one album it owns while unrelated albums grow: 20 and
2,000 albums in PR Gates (minutes), plus 14,673 (the production-calibration
library) in the `write-footprint` heavy gate, whose runner sets
``ALBUM_HAVEN_WRITE_FOOTPRINT_SCALE=calibration`` and whose cluster runs with
data checksums, so hint-bit full-page images show as in production.

- Row width stays flat from 20 albums to the largest size, and no size writes a
  catalog row.
- Every measured window starts at a CHECKPOINT, so its full-page images are the
  pages the save touches first. They count with the rest of the WAL, which stays
  flat from 2,000 to 14,673 albums and under the contract's ceiling at 2,000.
  Each ceiling is the largest WAL measured at 2,000 albums on 2026-12-04 (local
  PostgreSQL 18, without and with data checksums) plus the 16 KiB WAL grace; a
  fix that lowers a contract's WAL lowers its ceiling with it.
- The publication's shared-buffer reads stay flat between the two largest sizes;
  a seeded publication that reads all of `library.gallery_membership_entries`
  must fail that budget.

The measurement and the "own isolated database" proof live in
`tests/py/postgres_write_footprint.py`; without that database the contracts fail
rather than skip.
"""

from __future__ import annotations

import hashlib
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

SCALE_ENV = "ALBUM_HAVEN_WRITE_FOOTPRINT_SCALE"
CALIBRATION = os.environ.get(SCALE_ENV) == "calibration"
# 14,673 is the production-calibration synthetic library's album count.
ALBUM_SIZES = (20, 2_000, 14_673) if CALIBRATION else (20, 2_000)
_ALBUMS_PER_FILLER_ARTIST = 4
_ROOT_ID = "footprint-main"


def _published(library: "FootprintLibrary") -> object:
    """The publication a save queues: the keyed drain of its journaled albums
    (`queue_journaled_relation_drain`), run here on the caller's thread."""
    from music_app.services.gallery_projection_postgres import drain_journaled_relations

    return drain_journaled_relations(library.config, connect=isolatedPostgres._connect)


@dataclass(frozen=True)
class Contract:
    name: str
    # The registered interactions whose Postgres writes this contract measures.
    interactions: tuple[str, ...]
    owned_album: str
    run: Callable[["FootprintLibrary"], object]
    # WAL ceiling at 2,000 albums: (without, with) data checksums; None for a seeded defect.
    wal_ceiling: tuple[int, int] | None
    # Unmeasured, before each window.
    prepare: Callable[["FootprintLibrary"], object] = _published
    bounded_reads: bool = False


class FootprintLibrary:
    """A migrated isolated library: owned albums plus a growing set of unrelated ones."""

    def __init__(self, runtime_url: str, music_root: Path):
        from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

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
            # Names as varied as real ones, so a library-wide value compresses like real data.
            artist = f"Filler {_word(index // _ALBUMS_PER_FILLER_ARTIST)}"
            item = self.entry(artist, f"Album {_word(-1 - index)}")
            self.file_cache[item["path"]] = item
            self.fillers += 1
        self.save_snapshot()
        # A full scan is followed by startup's relation and gallery baselines.
        from music_app.services.gallery_projection_postgres import initialize_gallery_membership
        from music_app.services.relation_projection_postgres import ensure_relation_projection_ready

        assert ensure_relation_projection_ready(self.config).get("ready")
        initialize_gallery_membership(self.config)

    def save_snapshot(self) -> object:
        # As the scan publication calls it (`state.py`, `postgres_relation_projection`).
        return self.adapter.save_snapshot(
            {path: _persisted(entry) for path, entry in self.file_cache.items()},
            "write-footprint", time.time(), observed_library_root_ids={_ROOT_ID},
            rebuild_relation_projection=True,
        )

    def next_edit(self) -> int:
        self.edits += 1
        return self.edits

    def retitled(self, album: str) -> dict[str, dict[str, object]]:
        """The owned album's first track with a new title, also kept in the file cache."""
        path = self.owned_paths(album)[0]
        self.file_cache[path] = {**self.file_cache[path], "title": f"Edit {self.next_edit():06d}"}
        return {path: _persisted(self.file_cache[path])}


def _word(seed: int) -> str:
    return hashlib.sha256(str(seed).encode()).hexdigest()[:16]


def _persisted(entry: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in entry.items() if key != "footprint_owner"}


def _save_snapshot(library: FootprintLibrary) -> object:
    library.retitled("Snapshot Album")
    return library.save_snapshot()


def _edit_tags_save(library: FootprintLibrary, album: str = "Edit Tags Album") -> object:
    from music_app.services import cache

    return cache.save_cache_updates_to_disk_for_config(library.config, library.retitled(album))


def _structural_save(library: FootprintLibrary, album: str = "Structural Album") -> object:
    paths = library.owned_paths(album)
    previous = {path: _persisted(library.file_cache[path]) for path in paths}
    renamed = f"{album} Renamed" if previous[paths[0]]["album"] == album else album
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
        metadata_reader=lambda path: _persisted(library.file_cache[str(path)]), wait=lambda _seconds: None,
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


CONTRACTS = {
    "save_snapshot": Contract(
        "scan publication save_snapshot",
        ("py:services/state.py#_hydrate_library_state_worker", "py:services/state.py#refresh_relation_views_for_state"),
        "Snapshot Album", _save_snapshot, (19_772_784, 28_023_632),
    ),
    "edit_tags_save": Contract(
        "Edit Tags save (save_cache_updates_to_disk_for_config)",
        ("py:services/cache.py#save_cache_updates_to_disk_for_config",
         "py:routes/api_wave_a_asgi_routes.py#utilities_edit_tags"),
        "Edit Tags Album", _edit_tags_save, (613_040, 677_368),
    ),
    "structural_save": Contract(
        "structural tag save (persist_structural_tag_edit)",
        ("py:services/save_tasks.py#finalize_structural_tag_edit_save_task",),
        "Structural Album", _structural_save, (617_392, 688_544),
    ),
    "watcher_pass": Contract(
        "watcher pass (TargetedLibraryReconciler.reconcile)",
        ("py:services/targeted_library_reconciliation.py#TargetedLibraryReconciler.reconcile",),
        "Watcher Album", _watcher_pass, (563_128, 611_928),
    ),
    "cover_selection_save": Contract(
        "cover selection save (persist_cover_selection)",
        ("py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_local_select",
         "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_save_remote"),
        "Cover Album", _cover_selection_save, (241_960, 266_680),
    ),
    "gallery_publication": Contract(
        "relation and gallery publication after a save (drain_journaled_relations)",
        ("py:services/gallery_projection_postgres.py#_schedule_gallery_projection_refresh",
         "py:services/scoped_relation_projection.py#publish_affected_relation_projection_or_defer"),
        "Gallery Album", _published, (232_192, 341_904),
        prepare=lambda library: _structural_save(library, "Gallery Album"), bounded_reads=True,
    ),
}


def _publication_reading_all_gallery_membership(library: FootprintLibrary) -> object:
    """Seeded defect: the publication plus a read of every gallery membership row."""
    result = _published(library)
    with isolatedPostgres._connect(library.config["ALBUM_HAVEN_APP_DATABASE_URL"]) as connection:
        connection.execute("select sum(length(entries::text)) from library.gallery_membership_entries as entries").fetchone()
    return result


SEEDED_CONTRACTS = {
    "publication_reading_all_gallery_membership": Contract(
        "seeded publication reading all of library.gallery_membership_entries", (),
        "Seeded Read Album", _publication_reading_all_gallery_membership, None,
        prepare=lambda library: _structural_save(library, "Seeded Read Album"), bounded_reads=True,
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
    """Measures every contract (and the seeded ones) at each size, growing the
    unrelated albums between sizes. Yields (results, data checksums on)."""
    from music_app.services import cache, gallery_projection_postgres
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore

    setup_url, runtime_url = _isolated_urls()
    with isolatedPostgres._connect(setup_url) as connection:
        isolatedPostgres._assert_connected_role(connection, isolatedPostgres.SETUP_ROLE)
        connection.execute("drop schema if exists app, integration, library, ops cascade")
        connection.commit()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    probe = WriteFootprintProbe(setup_url, runtime_url)
    library = FootprintLibrary(runtime_url, tmp_path_factory.mktemp("footprint") / "Music")
    patches = pytest.MonkeyPatch()
    measured = {**CONTRACTS, **SEEDED_CONTRACTS}
    results: dict[str, dict[int, WriteFootprint] | BaseException] = {key: {} for key in measured}
    try:
        PostgresLibraryRootSettingsStore(library.config).save_settings(
            {"main_library_roots": [library.root], "hoarding_library_roots": [], "new_arrivals_roots": []}
        )
        patches.setattr(cache, "_select_runtime_scan_cache_adapter", lambda _config: library.adapter)
        # Queued publications run in the publication contract's own window instead.
        patches.setattr(gallery_projection_postgres, "_queue", lambda *_a, **_k: None)
        for contract in measured.values():
            library.add_owned_album(contract.owned_album)
        probe.install()
        checksums = probe.data_checksums()
        if CALIBRATION and not checksums:
            pytest.fail("The write-footprint gate's cluster must run with data checksums (initdb --data-checksums).")
        for size in ALBUM_SIZES:
            library.grow_to(size)
            for key, contract in measured.items():
                if isinstance(results[key], BaseException):
                    continue
                try:
                    results[key][size] = probe.measure_settled(
                        lambda contract=contract: contract.run(library),
                        prepare=lambda contract=contract: contract.prepare(library),
                    )
                except Exception as error:  # reported by that contract's own test
                    results[key] = error
        yield results, checksums
    finally:
        patches.undo()
        probe.uninstall()
        isolatedPostgres.reset_application_tables(setup_url)


def _violations(write_footprints, key, contract):
    results, checksums = write_footprints
    measured = results[key]
    if isinstance(measured, BaseException):
        raise measured
    for size, footprint in sorted(measured.items()):
        print(f"{key} at {size} albums: {footprint}")
    return write_footprint_violations(
        contract.name, measured, bounded_reads=contract.bounded_reads,
        wal_ceiling=None if contract.wal_ceiling is None else contract.wal_ceiling[checksums],
    )


@pytest.mark.parametrize("key", sorted(CONTRACTS))
def test_postgres_write_footprint_stays_flat_as_unrelated_albums_grow(write_footprints, key):
    violations = _violations(write_footprints, key, CONTRACTS[key])
    assert not violations, "\n".join(violations)


def test_a_publication_that_reads_all_gallery_membership_fails_the_read_budget(write_footprints):
    key = "publication_reading_all_gallery_membership"
    violations = _violations(write_footprints, key, SEEDED_CONTRACTS[key])
    assert any(": buffer_reads grew from " in violation for violation in violations), violations


def test_every_write_footprint_contract_names_registered_interactions():
    from tests.py.bounded_interactions import _checked_in_entries

    registered = _checked_in_entries()
    missing = {
        key: [interaction for interaction in contract.interactions if interaction not in registered]
        for key, contract in CONTRACTS.items()
    }
    assert not any(missing.values()), missing
