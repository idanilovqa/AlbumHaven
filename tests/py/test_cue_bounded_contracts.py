"""Bounded-interaction contracts for CUE metadata reads and CUE program reconciliation.

Each contract runs the registered entrypoint itself at the registry's small and
production cardinalities. Only the Postgres connection is replaced, by an
in-memory stand-in that answers the CUE writer's statements and counts each
connection it hands out; the filesystem and media work is real and counted.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
from tests.py.filesystem_operation_counting import count_filesystem_and_media

_CUE_TEXT = (
    'PERFORMER "Synthetic Performer"\r\n'
    'TITLE "Synthetic Image Album {index}"\r\n'
    "REM DATE 1999\r\n"
    'FILE "image.flac" WAVE\r\n'
    "  TRACK 01 AUDIO\r\n"
    '    TITLE "First"\r\n'
    "    INDEX 01 00:00:00\r\n"
    "  TRACK 02 AUDIO\r\n"
    '    TITLE "Second"\r\n'
    "    INDEX 01 00:30:00\r\n"
)


def _registered(interaction_id: str) -> dict[str, object]:
    from tests.py.bounded_interactions import _checked_in_entries

    entry = _checked_in_entries()[interaction_id]
    growth = entry["growth"]
    return {
        "interaction_id": interaction_id,
        "small": entry["cardinalities"]["small"],
        "large": entry["cardinalities"]["production"],
        "budgets": entry["budgets"],
        "growth": (growth["metric"], growth["largeMinusSmallMax"]),
    }


def _image_album(folder: Path, index: int = 0) -> tuple[Path, Path]:
    """One CUE image rip: an untagged image file and the sheet that plays it."""
    folder.mkdir(parents=True)
    image = folder / "image.flac"
    image.write_bytes(b"not audio")
    sheet = folder / "album.cue"
    sheet.write_bytes(_CUE_TEXT.format(index=index).encode("utf-8"))
    return image, sheet


def _sibling_albums(root: Path, count: int) -> None:
    for index in range(count):
        folder = root / f"Artist {index:05d}" / "Album"
        folder.mkdir(parents=True)
        (folder / "01.flac").write_bytes(b"track")


class _Cursor:
    def __init__(self, rows=()):
        self._rows = list(rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _CueConnection:
    """Answers the CUE writer's statements; every connection handed out is one lease."""

    def __init__(self, counts: OperationCounts):
        self._counts = counts
        self._next_id = 100

    def __enter__(self):
        self._counts.count("pool_leases")
        return self

    def __exit__(self, *_exc):
        return False

    def commit(self):
        self._counts.count("transactions")

    def _id(self):
        self._next_id += 1
        return self._next_id

    def execute(self, sql, params=None):
        self._counts.count("sql_statements")
        text = " ".join(str(sql).casefold().split())
        if "cue_persistence_context" in text:
            return _Cursor([{"library_id": 1, "library_root_id": 2, "album_id": 3, "artist_id": 4}])
        if "cue_previous_program" in text or "cue_existing_tracks" in text or "cue_retired_tracks" in text:
            return _Cursor()
        if "cue_performer_artist" in text:
            return _Cursor([{"id": 44}])
        if "insert into library.cue_programs" in text:
            return _Cursor([{"id": self._id()}])
        if "insert into library.cue_media_sources" in text:
            return _Cursor([{"id": self._id(), "private_path": params["private_path"]}])
        if "insert into library.local_tracks" in text:
            return _Cursor([{"id": self._id(), "track_key": params["track_key"]}])
        if "cue_external_write_active_program" in text:
            return _Cursor([{"id": 7}])
        return _Cursor()


def _adapter(counts: OperationCounts, monkeypatch):
    from music_app.services import scan_cache_persistence as persistence

    monkeypatch.setattr(persistence, "Jsonb", None)
    return persistence.PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@127.0.0.1:1/unreachable"},
        connect=lambda _url: _CueConnection(counts),
    )


def test_cue_metadata_read_lists_only_its_own_folder_at_production_library_size(tmp_path, monkeypatch):
    """An untagged image file takes its album tags from the CUE sheet beside it, never from the library."""
    from music_app.services import metadata

    def run(album_count: int) -> OperationCounts:
        root = tmp_path / f"library-{album_count}"
        _sibling_albums(root, album_count)
        image, _sheet = _image_album(root / "Image Artist" / "Image Album")
        counts = OperationCounts()
        with count_filesystem_and_media(monkeypatch, counts, media_modules=(metadata,)):
            entry = metadata.read_metadata_for_file(image)
        assert entry["album"] == "Synthetic Image Album 0"
        assert entry["album_artist"] == "Synthetic Performer"
        return counts

    measure_scale_pair(run=run, **_registered("py:services/metadata.py#read_metadata_for_file"))


def test_cue_source_reconcile_writes_every_program_on_one_connection_at_production_candidate_count(
    tmp_path, monkeypatch,
):
    """Freeze guard (BI-05): each discovered CUE program leased a connection of its own."""
    from music_app.services.library_indexing import discover_cue_sources

    def run(candidate_count: int) -> OperationCounts:
        root = (tmp_path / f"library-{candidate_count}").resolve()
        sheets, durations = [], {}
        for index in range(candidate_count):
            image, sheet = _image_album(root / f"Artist {index:05d}" / "Album", index)
            sheets.append(sheet)
            durations[str(image)] = {"duration_seconds": 60}
        candidates = discover_cue_sources(root, sheets, metadata_by_path=durations, root_id="main")
        assert len(candidates) == candidate_count and not any(item.program.problems for item in candidates)
        missing = root / "Removed Artist" / "Removed Album" / "album.cue"
        counts = OperationCounts()
        adapter = _adapter(counts, monkeypatch)
        with count_filesystem_and_media(monkeypatch, counts):
            results = adapter.reconcile_cue_sources(
                root_id="main", candidates=candidates, changed_paths=(str(missing),),
            )
        assert len(results) == candidate_count
        assert all(len(result.new_track_ids) == 2 for result in results)
        return counts

    measure_scale_pair(
        run=run, **_registered("py:services/scan_cache_persistence.py#PostgresScanCacheAdapter.reconcile_cue_sources"),
    )


def test_cue_external_write_reconcile_reads_only_the_corrected_sheet_at_production_library_size(
    tmp_path, monkeypatch,
):
    from music_app.services import scan_cache_persistence as persistence
    from music_app.services.cue_external_writer import CueExternalWritePlan, CueExternalWriteService

    def run(album_count: int) -> OperationCounts:
        root = (tmp_path / f"library-{album_count}").resolve()
        _sibling_albums(root, album_count)
        image, sheet = _image_album(root / "Image Artist" / "Image Album")
        counts = OperationCounts()
        adapter = _adapter(counts, monkeypatch)
        monkeypatch.setattr(persistence, "select_scan_cache_adapter", lambda _config: adapter)
        service = CueExternalWriteService(
            {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@127.0.0.1:1/unreachable",
             "SUPPORTED_EXTENSIONS": {".flac"}},
            connect=lambda _url: _CueConnection(counts),
        )
        plan = CueExternalWritePlan(
            program_id=5, source_kind="external", root_id="main", root_path=root, source_path=sheet,
            source_bytes=sheet.read_bytes(), corrections=(), media_durations={str(image): 60.0},
        )
        with count_filesystem_and_media(monkeypatch, counts):
            assert service._reconcile_program(plan) == 7
        return counts

    measure_scale_pair(
        run=run, **_registered("py:services/cue_external_writer.py#CueExternalWriteService._reconcile_program"),
    )


class _SheetConnection(_CueConnection):
    """Answers the sheet album save's own statements: the program's image, and its tracks following it."""

    def __init__(self, counts: OperationCounts, image: Path):
        super().__init__(counts)
        self._image = image

    def execute(self, sql, params=None):
        self._counts.count("sql_statements")
        if "cue_program_images" in str(sql):
            self._counts.returned_rows += 1
            return _Cursor([{"private_path": str(self._image)}])
        return _Cursor()  # cue_tracks_follow_image_album: the album was renamed in place, no track moved


def test_cue_sheet_album_save_reads_only_its_own_image_at_production_library_size(tmp_path, monkeypatch):
    """A CUE album renamed on one track saves the sheet's image entry, read by key, as one structural tag edit of
    that image, however large the library. As in the Edit Tags finalize and tag-edit recovery contracts, the
    inventory and its structural save are stand-ins; the save's own statements and the files are counted."""
    from music_app.services import cache, scan_cache_persistence
    from music_app.services.cue_corrections import CueCorrectionService, save_sheet_fields_in_background

    def run(album_count: int) -> OperationCounts:
        root = (tmp_path / f"library-{album_count}").resolve()
        _sibling_albums(root, album_count)
        image, _sheet = _image_album(root / "Image Artist" / "Image Album")
        inventory = {
            str(root / f"Artist {index:05d}" / "Album" / "01.flac"): {"album": "Album"} for index in range(album_count)
        }
        inventory[str(image)] = {"album": "Synthetic Image Album 0", "album_artist": "Synthetic Performer"}
        counts = OperationCounts()
        saved = []

        class Inventory:
            def load_file_entries(self, paths):
                counts.count("sql_statements")
                found = {path: dict(inventory[path]) for path in paths if path in inventory}
                counts.returned_rows += len(found)
                return found

        def persist(_config, *, changed_paths, updated_file_entries, changed_field_names, before_commit, **_options):
            counts.count("sql_statements")
            before_commit(_SheetConnection(counts, image))
            saved.append(({path: updated_file_entries[path]["album"] for path in changed_paths}, changed_field_names))

        monkeypatch.setattr(scan_cache_persistence, "select_scan_cache_adapter", lambda _config: Inventory())
        monkeypatch.setattr(cache, "persist_structural_tag_edit_for_config", persist)
        service = CueCorrectionService(
            {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@127.0.0.1:1/unreachable"},
            connect=lambda _url: _SheetConnection(counts, image),
        )
        with count_filesystem_and_media(monkeypatch, counts):
            save_sheet_fields_in_background(service, program_id=5, sheet_fields={"album": "Renamed Album"})
        assert saved == [({str(image): "Renamed Album"}, {"album"})]
        return counts

    measure_scale_pair(run=run, **_registered("py:services/cue_corrections.py#save_sheet_fields_in_background"))


@pytest.fixture(autouse=True)
def _no_database(monkeypatch):
    import psycopg

    def refuse(*_args, **_kwargs):
        raise psycopg.OperationalError("bounded-interaction contracts never connect to Postgres")

    monkeypatch.setattr(psycopg, "connect", refuse)
    yield SimpleNamespace()
