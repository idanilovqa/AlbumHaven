from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

import pytest


def _rename_when_released(source: Path, destination: Path) -> None:
    """Rename a folder the test has just written, waiting for Windows to release its files."""
    # Windows denies renaming a folder (WinError 5) while another process, such as an antivirus or
    # indexer scanning a file just written into it, still holds that file open. The rename is the
    # test's own setup, not reconciler work, so it waits for the handle to close instead of failing.
    deadline = time.monotonic() + 10
    while True:
        try:
            source.rename(destination)
            return
        except PermissionError:
            if os.name != "nt" or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


class RecordingRepository:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []
        self.cue_calls: list[dict[str, object]] = []

    def load_folder_entries(self, paths, **_gone):
        return self.load_file_entries(paths), False

    def persist_targeted_inventory_mutation(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "inventory_mutation_revision": 12,
            "affected_album_keys": ["broadcast::tender buttons"],
            "new_track_paths": list(kwargs["active_file_entries"]),
        }

    def reconcile_cue_sources(self, **kwargs):
        self.cue_calls.append(kwargs)

    def load_file_entries(self, _paths):
        return {}


def _request(
    *,
    root_id: str = "main",
    paths: tuple[Path, ...] = (),
    deleted_paths: tuple[Path, ...] = (),
    deleted_subtrees: tuple[Path, ...] = (),
    preserved_subtrees: tuple[Path, ...] = (),
    moves: tuple[tuple[Path, Path], ...] = (),
    file_count_changes: tuple[tuple[Path, int], ...] = (),
):
    return SimpleNamespace(
        root_id=root_id,
        paths=paths,
        deleted_paths=deleted_paths,
        deleted_subtrees=deleted_subtrees,
        preserved_subtrees=preserved_subtrees,
        moves=moves,
        file_count_changes=file_count_changes,
    )


@pytest.mark.parametrize("unstable", [False, True])
def test_incoming_directory_move_reconciles_contained_descendants_atomically(tmp_path, unstable):
    from music_app.services.library_watch import normalize_library_event
    from music_app.services.library_event_coordinator import LibraryEventCoordinator
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    root = tmp_path / "Music"
    album = root / "Owner" / "Imported"
    first = album / "01.flac"
    second = album / "Disc 2" / "02.flac"
    second.parent.mkdir(parents=True)
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    outside = tmp_path / "private.flac"
    outside.write_bytes(b"outside")
    (album / "escape.flac").symlink_to(outside)
    roots = [{"id": "main", "path": str(root), "category": "main_library_roots"}]
    requests = []
    coordinator = LibraryEventCoordinator(emit_request=requests.append, wait=lambda _seconds: None)
    event = normalize_library_event("moved", tmp_path / "old-location", roots=roots, destination=album, is_directory=True)
    assert event is not None
    coordinator.accept(event)
    coordinator.flush()
    assert len(requests) == 1
    repository = RecordingRepository()
    parsed = []
    samples = 0

    def stat(path):
        nonlocal samples
        samples += 1
        return SimpleNamespace(st_size=samples if unstable and path == second else path.stat().st_size, st_mtime_ns=1)

    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}}, repository=repository, root_definitions=roots,
        metadata_reader=lambda path: parsed.append(path) or {"path": str(path), "album": "Imported", "album_artist": "Owner", "artist": "Owner", "title": path.stem},
        stat_path=stat, wait=lambda _seconds: None,
    )
    result = reconciler.reconcile(requests[0])
    if unstable:
        assert result.health == "stable_write_unavailable"
        assert parsed == [] and repository.calls == []
    else:
        assert set(parsed) == {first, second}
        assert len(repository.calls) == 1
        assert set(repository.calls[0]["active_file_entries"]) == {str(first), str(second)}


def test_targeted_reconciler_parses_only_requested_files_and_never_full_scans(
    tmp_path,
    monkeypatch,
):
    from music_app.services.targeted_library_reconciliation import (
        TargetedLibraryReconciler,
    )
    from music_app.services import library_indexing

    root = tmp_path / "Music"
    requested = root / "Broadcast" / "Tender Buttons" / "01.mp3"
    requested.parent.mkdir(parents=True)
    requested.write_bytes(b"media")
    parsed: list[Path] = []
    repository = RecordingRepository()
    monkeypatch.setattr(
        library_indexing,
        "scan_library_file_cache",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("targeted reconciliation must not run the full scanner")
        ),
    )

    reconciler = TargetedLibraryReconciler(
        {"IMAGE_EXTENSIONS": {".jpg"}},
        repository=repository,
        root_definitions=[
            {"id": "main", "path": root, "category": "main_library_roots"}
        ],
        metadata_reader=lambda path: (
            parsed.append(path)
            or {
                "path": str(path),
                "album": "Tender Buttons",
                "album_artist": "Broadcast",
                "artist": "Broadcast",
                "title": "I Found the F",
                "track_number": 1,
                "disc_number": 1,
                "mtime": 1.0,
                "size": 5,
            }
        ),
    )

    result = reconciler.reconcile(_request(paths=(requested,)))

    assert parsed == [requested]
    assert result.revision == 12
    assert result.affected_album_keys == ("broadcast::tender buttons",)
    assert result.active_track_paths == (str(requested),)
    assert result.new_track_paths == (str(requested),)
    # Every touched file is named, so projections may be patched by path.
    assert result.paths_complete is True
    assert repository.calls[0]["root_id"] == "main"
    entries = repository.calls[0]["active_file_entries"]
    assert list(entries) == [str(requested)]
    assert entries[str(requested)]["library_root_id"] == "main"
    assert entries[str(requested)]["library_root_category"] == "main_library"


@pytest.mark.parametrize("changed_name", ["album.cue", "image.flac"])
def test_targeted_reconciler_rebuilds_cue_for_changed_program_or_media(tmp_path, changed_name):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    root = tmp_path / "Music"
    album = root / "Artist" / "Album"
    album.mkdir(parents=True)
    audio = album / "image.flac"
    cue = album / "album.cue"
    audio.write_bytes(b"synthetic audio")
    cue.write_text(
        'FILE "image.flac" WAVE\n  TRACK 01 AUDIO\n    INDEX 01 00:00:00\n',
        encoding="utf-8",
    )
    repository = RecordingRepository()
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}, "CUE_EXTENSIONS": {".cue"}, "IMAGE_EXTENSIONS": set()},
        repository=repository,
        root_definitions=[{"id": "main", "path": root, "category": "main_library_roots"}],
        metadata_reader=lambda path: {
            "path": str(path), "title": "Image", "album": "Album", "artist": "Artist",
            "album_artist": "Artist", "embedded_cue": None,
        },
        wait=lambda _seconds: None,
    )

    result = reconciler.reconcile(_request(paths=(album / changed_name,)))

    assert result.revision == 12
    assert set(repository.calls[0]["active_file_entries"]) == {str(audio)}
    assert len(repository.cue_calls) == 1
    [candidate] = repository.cue_calls[0]["candidates"]
    assert candidate.source_identity == "Artist/Album/album.cue"
    assert candidate.media_paths == (audio.resolve(),)


def test_a_catch_up_rereads_an_untagged_image_its_cue_sheet_names_and_reuses_a_tagged_one(tmp_path):
    """CUE-ARTIST-01: a catch-up reuses unchanged files, but an untagged image stored before its CUE sheet was read
    (the CUE test album's WAV, "album haven") is read beside the sheet so its album takes the sheet's artist."""
    from music_app.services.metadata import FILE_METADATA_SCHEMA_VERSION
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    root = tmp_path / "Music"
    untagged, tagged = root / "Haven" / "image.wav", root / "Tagged" / "image.wav"
    for audio in (untagged, tagged):
        audio.parent.mkdir(parents=True)
        audio.write_bytes(b"synthetic audio")
        (audio.parent / "album.cue").write_text(
            'PERFORMER "Album Haven Synthetic Test"\nTITLE "Four Tone CUE Boundary Fixture"\n'
            'FILE "image.wav" WAVE\n  TRACK 01 AUDIO\n    INDEX 01 00:00:00\n',
            encoding="utf-8",
        )

    def stored(path, album, album_artist):
        stat = path.stat()
        return {"path": str(path), "mtime": stat.st_mtime, "size": stat.st_size, "title": "image",
                "album": album, "album_artist": album_artist, "artist": album_artist, "artists": [album_artist],
                "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION, "release_date": None,
                "compilation_tag": None}

    class StoredRepository(RecordingRepository):
        def load_file_entries(self, paths):
            entries = {str(untagged): stored(untagged, "", "Unknown Artist"), str(tagged): stored(tagged, "A", "B")}
            return {str(path): entries[str(path)] for path in paths if str(path) in entries}

    read_paths = []
    repository = StoredRepository()
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".wav"}, "CUE_EXTENSIONS": {".cue"}, "IMAGE_EXTENSIONS": set()},
        repository=repository,
        root_definitions=[{"id": "main", "path": root, "category": "main_library_roots"}],
        metadata_reader=lambda path: read_paths.append(path) or stored(
            path, "Four Tone CUE Boundary Fixture", "Album Haven Synthetic Test"),
        wait=lambda _seconds: None,
    )

    reconciler.reconcile(
        _request(paths=(untagged.parent, tagged.parent)), reuse_unchanged_entries=True, require_stable_writes=False,
    )

    assert [path.resolve() for path in read_paths] == [untagged.resolve()]
    entries = repository.calls[0]["active_file_entries"]
    assert {entry["album_artist"] for entry in entries.values()} == {"Album Haven Synthetic Test", "B"}


@pytest.mark.parametrize("deleted_name", ["album.cue", "image.flac"])
def test_targeted_reconciler_reports_deleted_cue_dependency_to_persistence(tmp_path, deleted_name):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    root = tmp_path / "main"
    deleted_path = root / "Artist" / "Album" / deleted_name
    repository = RecordingRepository()
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}, "CUE_EXTENSIONS": {".cue"}, "IMAGE_EXTENSIONS": set()},
        repository=repository,
        root_definitions=[{"id": "main", "path": root, "category": "main_library_roots"}],
    )

    reconciler.reconcile(_request(deleted_paths=(deleted_path,)))

    assert repository.cue_calls == [{
        "root_id": "main",
        "candidates": (),
        "changed_paths": (str(deleted_path),),
    }]


def test_targeted_reconciler_persists_cue_candidates_under_their_own_roots(tmp_path):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    source_root = tmp_path / "main"
    destination_root = tmp_path / "archive"
    source = source_root / "Artist" / "Old Album"
    destination = destination_root / "Artist" / "Album"
    destination.mkdir(parents=True)
    (destination / "image.flac").write_bytes(b"synthetic audio")
    (destination / "album.cue").write_text(
        'FILE "image.flac" WAVE\n  TRACK 01 AUDIO\n    INDEX 01 00:00:00\n',
        encoding="utf-8",
    )

    repository = RecordingRepository()
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}, "CUE_EXTENSIONS": {".cue"}, "IMAGE_EXTENSIONS": set()},
        repository=repository,
        root_definitions=[
            {"id": "main", "path": source_root, "category": "main_library_roots"},
            {"id": "archive", "path": destination_root, "category": "hoarding_library_roots"},
        ],
        metadata_reader=lambda path: {
            "path": str(path), "title": "Image", "album": "Album", "artist": "Artist",
            "album_artist": "Artist", "embedded_cue": None,
        },
        wait=lambda _seconds: None,
    )

    reconciler.reconcile(_request(moves=(SimpleNamespace(
        source=source, destination=destination, source_root_id="main",
        destination_root_id="archive", is_directory=True,
    ),)))

    assert [call["root_id"] for call in repository.cue_calls] == ["archive", "main"]
    assert len(repository.cue_calls[0]["candidates"]) == 1
    assert repository.cue_calls[1] == {
        "root_id": "main",
        "candidates": (),
        "changed_paths": (str(source),),
    }


def test_targeted_reconciler_rebuilds_complete_album_folder_from_sibling_files(
    tmp_path,
):
    from music_app.services.targeted_library_reconciliation import (
        TargetedLibraryReconciler,
    )

    root = tmp_path / "Music"
    album = root / "Artist" / "Album"
    requested = album / "01.flac"
    sibling = album / "02.flac"
    album.mkdir(parents=True)
    requested.write_bytes(b"one")
    sibling.write_bytes(b"two")
    parsed: list[Path] = []
    repository = RecordingRepository()

    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": set()},
        repository=repository,
        root_definitions=[
            {"id": "main", "path": root, "category": "main_library_roots"}
        ],
        metadata_reader=lambda path: (
            parsed.append(path)
            or {
                "path": str(path),
                "album": "Album",
                "album_artist": "Artist",
                "artist": "Artist",
                "title": path.stem,
                "mtime": 1.0,
                "size": path.stat().st_size,
            }
        ),
    )

    reconciler.reconcile(_request(paths=(requested,)))

    assert parsed == [requested, sibling]
    assert set(repository.calls[0]["active_file_entries"]) == {
        str(requested),
        str(sibling),
    }


@pytest.mark.parametrize(
    ("category", "layout_mode", "album_relative", "first_disc_name"),
    [
        ("main_library_roots", "artist", "Owner/Multi Disc Album", "Disc 1"),
        (
            "main_library_roots",
            "genre/artist",
            "Rock/Owner/Multi Disc Album",
            "Disc 1",
        ),
        ("main_library_roots", "album-at-root", "Multi Disc Album", "Disc 1"),
        ("hoarding_library_roots", None, "Multi Disc Album", "Disc 1"),
        ("new_arrivals_roots", None, "Multi Disc Album", "Disc 1"),
        ("new_arrivals_roots", None, "Multi Disc Album", "CD1 (Bonus)"),
    ],
    ids=["artist", "genre-artist", "album-at-root", "hoard", "arrivals", "bonus-disc"],
)
def test_targeted_reconciler_rebuilds_all_disc_folders_for_one_album(
    tmp_path,
    category,
    layout_mode,
    album_relative,
    first_disc_name,
):
    from music_app.services.targeted_library_reconciliation import (
        TargetedLibraryReconciler,
    )

    root = tmp_path / "Music"
    album = root / album_relative
    changed = album / first_disc_name / "01.flac"
    untouched_guest = album / "Disc 2" / "02.flac"
    unrelated = album.parent / "Unrelated Album" / "01.flac"
    changed.parent.mkdir(parents=True)
    untouched_guest.parent.mkdir(parents=True)
    unrelated.parent.mkdir(parents=True)
    changed.write_bytes(b"one")
    untouched_guest.write_bytes(b"two")
    unrelated.write_bytes(b"unrelated")
    parsed: list[Path] = []
    repository = RecordingRepository()

    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": set()},
        repository=repository,
        root_definitions=[
            {
                "id": "main",
                "path": root,
                "category": category,
                **({"layout_mode": layout_mode} if layout_mode is not None else {}),
            }
        ],
        metadata_reader=lambda path: (
            parsed.append(path)
            or {
                "path": str(path),
                "album": "Multi Disc Album",
                "album_artist": "Owner",
                "artist": "Owner feat. Guest" if path == untouched_guest else "Owner",
                "title": path.stem,
                "disc_number": 2 if path == untouched_guest else 1,
                "mtime": 1.0,
                "size": path.stat().st_size,
            }
        ),
    )

    reconciler.reconcile(_request(paths=(changed,)))

    assert set(parsed) == {changed, untouched_guest}
    assert set(repository.calls[0]["active_file_entries"]) == {
        str(changed),
        str(untouched_guest),
    }


@pytest.mark.parametrize("requested_relative", ["loose.flac", "CD1 (Bonus)/01.flac"])
def test_targeted_reconciler_keeps_root_album_expansion_out_of_unrelated_albums(
    tmp_path, monkeypatch, requested_relative
):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    root = tmp_path / "Music"
    expected = {root / name for name in (
        "loose.flac", "02.flac", "CD1 (Bonus)/01.flac", "Disc 2/03.flac"
    )}
    unrelated = root / "Artist" / "Unrelated Album" / "01.flac"
    for media_path in expected | {unrelated}:
        media_path.parent.mkdir(parents=True, exist_ok=True)
        media_path.write_bytes(b"media")
    parsed: list[Path] = []
    enumerated: list[Path] = []
    original_scandir = os.scandir

    def record_scandir(directory):
        enumerated.append(Path(directory))
        return original_scandir(directory)

    monkeypatch.setattr(os, "scandir", record_scandir)
    repository = RecordingRepository()
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": set()},
        repository=repository,
        root_definitions=[{"id": "main", "path": root, "category": "main_library_roots"}],
        metadata_reader=lambda path: parsed.append(path) or {
            "path": str(path), "album": "Root Album", "album_artist": "Owner",
            "artist": "Owner", "title": path.stem, "mtime": 1.0, "size": 5,
        },
    )

    reconciler.reconcile(_request(paths=(root / requested_relative,)))

    assert set(parsed) == expected
    assert set(repository.calls[0]["active_file_entries"]) == {str(path) for path in expected}
    assert not any(path.is_relative_to(root / "Artist") for path in enumerated)


def test_targeted_reconciler_enumerates_each_affected_directory_once(tmp_path):
    from music_app.services.targeted_library_reconciliation import (
        TargetedLibraryReconciler,
    )

    root = tmp_path / "Music"
    album = root / "Artist" / "Album"
    album.mkdir(parents=True)
    tracks = tuple(album / f"{number:02}.flac" for number in range(1, 5))
    for track in tracks:
        track.write_bytes(b"media")
    repository = RecordingRepository()
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": set()},
        repository=repository,
        root_definitions=[
            {"id": "main", "path": root, "category": "main_library_roots"}
        ],
        metadata_reader=lambda path: {
            "path": str(path),
            "album": "Album",
            "album_artist": "Artist",
            "artist": "Artist",
            "title": path.stem,
            "mtime": 1.0,
            "size": 5,
        },
    )
    original = reconciler._supported_album_media
    enumerated_directories: list[Path] = []

    def record_enumeration(directory: Path, **kwargs):
        enumerated_directories.append(directory)
        return original(directory, **kwargs)

    reconciler._supported_album_media = record_enumeration

    reconciler.reconcile(_request(paths=tracks))

    assert enumerated_directories == [album]
    assert set(repository.calls[0]["active_file_entries"]) == {
        str(track) for track in tracks
    }


def test_targeted_reconciler_expands_distinct_casefold_colliding_directories(tmp_path):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    root = tmp_path / "Music"
    albums = [root / "Artist" / name for name in ("Straße", "Strasse")]
    for album in albums:
        album.mkdir(parents=True)
        for name in ("01.flac", "02.flac"):
            (album / name).write_bytes(b"media")
    assert not albums[0].samefile(albums[1])
    assert str(albums[0]).casefold() == str(albums[1]).casefold()
    repository = RecordingRepository()
    parsed = []
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": set()},
        repository=repository, root_definitions=[{"id": "main", "path": root}],
        wait=lambda _seconds: None,
        metadata_reader=lambda path: parsed.append(path) or {
            "path": str(path), "album": path.parent.name, "artist": "Artist",
        },
    )
    try:
        reconciler.reconcile(_request(paths=tuple(album / "01.flac" for album in albums)))
    finally:
        reconciler.stop()

    expected = {album / name for album in albums for name in ("01.flac", "02.flac")}
    assert set(parsed) == expected
    assert set(repository.calls[0]["active_file_entries"]) == {str(path) for path in expected}


def test_targeted_reconciler_reserves_what_it_read_until_it_has_published(
    tmp_path,
):
    from music_app.services.targeted_library_reconciliation import (
        TargetedLibraryReconciler,
    )

    root = tmp_path / "Music"
    album = root / "Artist" / "Album"
    requested = album / "01.flac"
    sibling = album / "02.flac"
    album.mkdir(parents=True)
    requested.write_bytes(b"one")
    sibling.write_bytes(b"two")
    events: list[str] = []
    acquired_keys: list[set[str]] = []

    class Lease:
        def release(self) -> None:
            events.append("released")

    class Repository(RecordingRepository):
        def persist_targeted_inventory_mutation(self, **kwargs):
            assert events == ["acquired", "read", "read"]
            events.append("persisted")
            return super().persist_targeted_inventory_mutation(**kwargs)

    def acquire(keys: set[str]) -> Lease:
        acquired_keys.append(keys)
        events.append("acquired")
        return Lease()

    repository = Repository()
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": set()},
        repository=repository,
        root_definitions=[{"id": "main", "path": root}],
        metadata_reader=lambda path: (
            events.append("read")
            or {
                "path": str(path),
                "album": "Album",
                "album_artist": "Artist",
                "artist": "Artist",
                "title": path.stem,
                "mtime": 1.0,
                "size": path.stat().st_size,
            }
        ),
        reservation_acquirer=acquire,
    )

    reconciler.reconcile(_request(paths=(requested,)))

    assert events == ["acquired", "read", "read", "persisted", "released"]
    expected_suffixes = {
        str(requested.resolve(strict=False)).casefold(),
        str(sibling.resolve(strict=False)).casefold(),
    }
    assert {
        key.removeprefix("path:").casefold()
        for key in acquired_keys[0]
    } == expected_suffixes


def test_targeted_reconciler_loads_current_exception_overrides_for_each_mutation(
    tmp_path,
):
    from music_app.services.targeted_library_reconciliation import (
        TargetedLibraryReconciler,
    )

    root = tmp_path / "Music"
    track = root / "Artist" / "Album" / "01.flac"
    track.parent.mkdir(parents=True)
    track.write_bytes(b"media")
    repository = RecordingRepository()
    current_overrides = {str(track): "Non-album rarity"}
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": set()},
        repository=repository,
        root_definitions=[{"id": "main", "path": root}],
        metadata_reader=lambda path: {
            "path": str(path),
            "album": "Album",
            "album_artist": "Artist",
            "artist": "Artist",
            "title": path.stem,
            "mtime": 1.0,
            "size": path.stat().st_size,
        },
        exception_overrides_provider=lambda: dict(current_overrides),
    )

    reconciler.reconcile(_request(paths=(track,)))
    current_overrides[str(track)] = ""
    reconciler.reconcile(_request(paths=(track,)))

    first_entry = repository.calls[0]["active_file_entries"][str(track)]
    second_entry = repository.calls[1]["active_file_entries"][str(track)]
    assert first_entry["exception_type"] == "Non-album rarity"
    assert second_entry["exception_type"] is None


def test_targeted_reconciler_keeps_move_endpoints_in_one_repository_mutation(tmp_path):
    from music_app.services.targeted_library_reconciliation import (
        TargetedLibraryReconciler,
    )

    root = tmp_path / "Music"
    source = root / "Old" / "01.flac"
    destination = root / "New" / "01.flac"
    destination.parent.mkdir(parents=True)
    destination.write_bytes(b"media")
    repository = RecordingRepository()
    reconciler = TargetedLibraryReconciler(
        {"IMAGE_EXTENSIONS": set()},
        repository=repository,
        root_definitions=[
            {"id": "main", "path": root, "category": "main_library_roots"}
        ],
        metadata_reader=lambda path: {
            "path": str(path),
            "album": "New",
            "album_artist": "Artist",
            "artist": "Artist",
            "title": "Track",
            "mtime": 1.0,
            "size": 5,
        },
    )

    move = SimpleNamespace(
        source=source,
        destination=destination,
        source_root_id="main",
        destination_root_id="main",
    )
    reconciler.reconcile(_request(moves=(move,)))

    assert len(repository.calls) == 1
    assert repository.calls[0]["deleted_paths"] == (str(source),)
    assert repository.calls[0]["moves"] == (
        {
            "source_path": str(source),
            "destination_path": str(destination),
            "source_root_id": "main",
            "destination_root_id": "main",
        },
    )
    assert list(repository.calls[0]["active_file_entries"]) == [str(destination)]


def test_targeted_reconciler_uses_destination_root_identity_for_cross_root_move(tmp_path):
    from music_app.services.targeted_library_reconciliation import (
        TargetedLibraryReconciler,
    )

    source_root = tmp_path / "Main"
    destination_root = tmp_path / "Hoard"
    source = source_root / "Old" / "01.flac"
    destination = destination_root / "New" / "01.flac"
    destination.parent.mkdir(parents=True)
    destination.write_bytes(b"media")
    repository = RecordingRepository()
    reconciler = TargetedLibraryReconciler(
        {"IMAGE_EXTENSIONS": set()},
        repository=repository,
        root_definitions=[
            {"id": "main", "path": source_root, "category": "main_library_roots"},
            {"id": "hoard", "path": destination_root, "category": "hoarding_library_roots"},
        ],
        metadata_reader=lambda path: {
            "path": str(path),
            "album": "New",
            "album_artist": "Artist",
            "artist": "Artist",
            "title": "Track",
            "mtime": 1.0,
            "size": 5,
        },
    )
    move = SimpleNamespace(
        source=source,
        destination=destination,
        source_root_id="main",
        destination_root_id="hoard",
    )

    reconciler.reconcile(_request(moves=(move,)))

    entry = repository.calls[0]["active_file_entries"][str(destination)]
    assert entry["library_root_id"] == "hoard"
    assert entry["library_root_category"] == "hoard"
    assert repository.calls[0]["moves"][0]["source_root_id"] == "main"
    assert repository.calls[0]["moves"][0]["destination_root_id"] == "hoard"


@pytest.mark.parametrize("cross_root", [False, True], ids=["same-root", "cross-root"])
def test_directory_move_reads_only_supported_media_in_destination_subtree(tmp_path, cross_root):
    from music_app.services.targeted_library_reconciliation import (
        TargetedLibraryReconciler,
    )

    root = tmp_path / "Music"
    destination_root = tmp_path / "Hoard" if cross_root else root
    destination_root_id = "hoard" if cross_root else "main"
    source = root / "Artist" / "Old Album"
    destination = destination_root / "Artist" / "New Album"
    disc = destination / "Disc 1"
    disc.mkdir(parents=True)
    first_track = destination / "01.flac"
    second_track = disc / "02.mp3"
    first_track.write_bytes(b"first")
    second_track.write_bytes(b"second")
    (destination / "cover.jpg").write_bytes(b"cover")
    (destination / "notes.txt").write_text("notes", encoding="utf-8")
    outside = (root if cross_root else tmp_path) / "Outside" / "private.flac"
    outside.parent.mkdir(parents=True)
    outside.write_bytes(b"private media")
    (destination / "03.flac").symlink_to(outside)
    root_definitions = [
        {"id": "main", "path": root, "category": "main_library_roots"}
    ]
    if cross_root:
        root_definitions.append(
            {"id": "hoard", "path": destination_root, "category": "hoarding_library_roots"}
        )
    parsed: list[Path] = []
    repository = RecordingRepository()
    reconciler = TargetedLibraryReconciler(
        {
            "SUPPORTED_EXTENSIONS": {".flac", ".mp3"},
            "IMAGE_EXTENSIONS": {".jpg"},
        },
        repository=repository,
        root_definitions=root_definitions,
        metadata_reader=lambda path: (
            parsed.append(path)
            or {
                "path": str(path),
                "album": "New Album",
                "album_artist": "Artist",
                "artist": "Artist",
                "title": path.stem,
                "mtime": 1.0,
                "size": path.stat().st_size,
            }
        ),
    )
    move = SimpleNamespace(
        source=source,
        destination=destination,
        source_root_id="main",
        destination_root_id=destination_root_id,
        is_directory=True,
    )

    reconciler.reconcile(_request(moves=(move,)))

    assert set(parsed) == {first_track, second_track}
    assert destination not in parsed
    assert repository.calls[0]["deleted_subtrees"] == (str(source),)
    assert set(repository.calls[0]["active_file_entries"]) == {
        str(first_track),
        str(second_track),
    }
    assert repository.calls[0]["moves"] == ({
        "source_path": str(source),
        "destination_path": str(destination),
        "source_root_id": "main",
        "destination_root_id": destination_root_id,
        "is_directory": True,
    },)
    assert {
        entry["library_root_id"]
        for entry in repository.calls[0]["active_file_entries"].values()
    } == {destination_root_id}


def test_targeted_reconciler_ignores_non_media_file_events(tmp_path):
    from music_app.services.targeted_library_reconciliation import (
        TargetedReconciliationResult,
        TargetedLibraryReconciler,
    )

    root = tmp_path / "Music"
    cover = root / "Artist" / "Album" / "cover.jpg"
    cover.parent.mkdir(parents=True)
    cover.write_bytes(b"cover")
    parsed: list[Path] = []
    repository = RecordingRepository()
    reconciler = TargetedLibraryReconciler(
        {
            "SUPPORTED_EXTENSIONS": {".flac", ".mp3"},
            "IMAGE_EXTENSIONS": {".jpg"},
        },
        repository=repository,
        root_definitions=[
            {"id": "main", "path": root, "category": "main_library_roots"}
        ],
        metadata_reader=lambda path: parsed.append(path) or {},
    )

    result = reconciler.reconcile(_request(paths=(cover,)))

    assert result == TargetedReconciliationResult(0, ())
    assert parsed == []
    assert repository.calls == []


def test_targeted_reconciler_does_not_invalidate_after_noop_deletion(tmp_path):
    from music_app.services.targeted_library_reconciliation import (
        TargetedReconciliationResult,
        TargetedLibraryReconciler,
    )

    root = tmp_path / "Music"
    root.mkdir()
    callbacks = []
    repository = SimpleNamespace(
        persist_targeted_inventory_mutation=lambda **_kwargs: {
            "inventory_mutation_revision": 0,
            "affected_album_keys": [],
        }
    )
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": {".png"}},
        repository=repository,
        root_definitions=[{"id": "main", "path": root}],
        after_commit=callbacks.append,
    )

    result = reconciler.reconcile(
        _request(deleted_subtrees=(root / "Artist" / "Album" / "art.png",))
    )

    assert result == TargetedReconciliationResult(0, ())
    assert callbacks == []


def test_targeted_reconciler_rejects_destructive_work_for_unhealthy_root(tmp_path):
    from music_app.services.targeted_library_reconciliation import (
        TargetedLibraryReconciler,
    )

    root = tmp_path / "Music"
    repository = RecordingRepository()
    reconciler = TargetedLibraryReconciler(
        {},
        repository=repository,
        root_definitions=[
            {"id": "main", "path": root, "category": "main_library_roots"}
        ],
    )

    result = reconciler.reconcile(
        _request(deleted_paths=(root / "missing.flac",)),
        root_healthy=False,
    )

    assert result.health == "root_unhealthy"
    assert result.revision == 0
    assert repository.calls == []


def test_targeted_reconciler_passes_root_scoped_deleted_subtrees_without_scanning(tmp_path):
    from music_app.services.targeted_library_reconciliation import (
        TargetedLibraryReconciler,
    )

    root = tmp_path / "Music"
    deleted_album = root / "Artist" / "Deleted Album"
    repository = RecordingRepository()
    reconciler = TargetedLibraryReconciler(
        {},
        repository=repository,
        root_definitions=[
            {"id": "main", "path": root, "category": "main_library_roots"}
        ],
    )

    result = reconciler.reconcile(_request(deleted_subtrees=(deleted_album,)))

    # A deleted folder's files are not named, so projections are rebuilt instead.
    assert result.paths_complete is False
    assert repository.calls[0]["root_id"] == "main"
    assert repository.calls[0]["deleted_subtrees"] == (str(deleted_album),)
    assert repository.calls[0]["active_file_entries"] == {}
    assert repository.cue_calls == [{
        "root_id": "main",
        "candidates": (),
        "changed_paths": (str(deleted_album),),
    }]


def test_targeted_reconciler_rejects_paths_outside_the_claimed_root(tmp_path):
    from music_app.services.targeted_library_reconciliation import (
        TargetedLibraryReconciler,
    )

    root = tmp_path / "Music"
    outside = tmp_path / "Elsewhere" / "track.flac"
    outside.parent.mkdir()
    outside.write_bytes(b"media")
    repository = RecordingRepository()
    reconciler = TargetedLibraryReconciler(
        {},
        repository=repository,
        root_definitions=[
            {"id": "main", "path": root, "category": "main_library_roots"}
        ],
        metadata_reader=lambda path: {"path": str(path)},
    )

    result = reconciler.reconcile(_request(paths=(outside,)))

    assert result.health == "invalid_path"
    assert repository.calls == []


def test_targeted_reconciler_replaces_live_root_definitions(tmp_path):
    from music_app.services.targeted_library_reconciliation import (
        TargetedLibraryReconciler,
    )

    old_root = tmp_path / "Old"
    new_root = tmp_path / "New"
    track = new_root / "Artist" / "Album" / "01.flac"
    track.parent.mkdir(parents=True)
    track.write_bytes(b"media")
    repository = RecordingRepository()
    reconciler = TargetedLibraryReconciler(
        {},
        repository=repository,
        root_definitions=[{"id": "old", "path": old_root}],
        metadata_reader=lambda path: {
            "path": str(path),
            "album": "Album",
            "album_artist": "Artist",
            "artist": "Artist",
            "title": "Track",
            "mtime": 1.0,
            "size": 5,
        },
    )

    reconciler.replace_roots([{"id": "new", "path": new_root}])
    result = reconciler.reconcile(_request(root_id="new", paths=(track,)))

    assert result.health == "healthy"
    assert repository.calls[0]["root_id"] == "new"
    assert repository.calls[0]["active_file_entries"][str(track)]["library_root_id"] == "new"


def test_targeted_projection_invalidation_clears_browse_and_utility_caches(monkeypatch):
    from music_app.services import state

    invalidated: list[str] = []
    postgres_invalidations: list[dict[str, object]] = []
    monkeypatch.setattr(
        state,
        "queue_journaled_relation_drain",
        lambda config: invalidated.append("gallery"),
        raising=False,
    )
    monkeypatch.setattr(
        state,
        "invalidate_problematic_albums_payload_cache",
        lambda library_state: invalidated.append("problems"),
        raising=False,
    )
    monkeypatch.setattr(
        state,
        "invalidate_utility_rules_payload_cache",
        lambda library_state: invalidated.append("rules"),
        raising=False,
    )
    monkeypatch.setattr(
        state,
        "invalidate_postgres_utility_projection_cache",
        lambda **kwargs: invalidated.append("postgres") or postgres_invalidations.append(kwargs),
        raising=False,
    )
    # Problematic Files reads its persisted index (251810c0e, owner decision 2026-11-19): the journal marks the
    # changed albums and index maintenance re-reads only those, so no Problematic Files cache kind is dropped.
    from music_app.services import problematic_index
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    monkeypatch.setattr(state, "library_browse_postgres_is_effective", lambda config: True)
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda repository: invalidated.append("pf-index"))

    def repository(config):
        fake = SimpleNamespace(
            _config=config,
            queue_utility_projection_prewarm=lambda kind: invalidated.append(f"prewarm:{kind}"),
        )
        fake.queue_settings_projection_prewarm = (
            lambda: PostgresLibraryBrowseRepository.queue_settings_projection_prewarm(fake)
        )
        return fake

    monkeypatch.setattr(state, "PostgresLibraryBrowseRepository", repository)
    library_state = {
        "_view_payload_root_browse_cache": {"cached": True},
        "inventory_mutation_revision": 3,
    }

    state.invalidate_targeted_library_projections(
        library_state,
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://example"},
        revision=4,
        affected_album_keys=("artist::album",),
    )

    assert library_state["_view_payload_root_browse_cache"] == {}
    assert library_state["inventory_mutation_revision"] == 4
    assert library_state["targeted_inventory_album_keys"] == ("artist::album",)
    assert invalidated == [
        "gallery", "problems", "rules", "postgres", "pf-index", "prewarm:loose-tracks", "prewarm:rules",
    ]
    assert postgres_invalidations == [{
        "database_url": "postgresql://example",
        "kinds": ("rules", "loose-tracks"),
    }]


def test_cover_only_invalidation_refreshes_no_library_projection(monkeypatch):
    from music_app.services import state

    for name in (
        "queue_journaled_relation_drain",
        "invalidate_problematic_albums_payload_cache",
        "invalidate_utility_rules_payload_cache",
        "invalidate_postgres_utility_projection_cache",
        "PostgresLibraryBrowseRepository",
    ):
        monkeypatch.setattr(state, name, lambda *_args, **_kwargs: pytest.fail("a cover-only commit reached library-wide work"))
    library_state = {
        "_view_payload_root_browse_cache": {"cached": True},
        "_problematic_albums_payload_cache": {"items": []},
        "_utility_rules_payload_cache": {"rules": []},
        "inventory_mutation_revision": 3,
    }

    state.invalidate_targeted_cover_projections(library_state, revision=3, affected_album_keys=("artist::album",))

    assert library_state["_view_payload_root_browse_cache"] == {}
    assert library_state["targeted_inventory_album_keys"] == ("artist::album",)
    assert "_problematic_albums_payload_cache" not in library_state
    assert "_utility_rules_payload_cache" not in library_state


def test_targeted_projection_invalidation_queues_the_settings_prewarm(monkeypatch):
    from music_app.services import state

    events: list[str] = []
    # The real drain would run on the cache-write thread, and fail, during a later test.
    monkeypatch.setattr(state, "queue_journaled_relation_drain", lambda config, **_options: None)
    monkeypatch.setattr(state, "invalidate_problematic_albums_payload_cache", lambda _: None)
    monkeypatch.setattr(state, "invalidate_utility_rules_payload_cache", lambda _: None)
    monkeypatch.setattr(state, "invalidate_postgres_utility_projection_cache", lambda **_: events.append("invalidate"))
    monkeypatch.setattr(state, "library_browse_postgres_is_effective", lambda config: True)
    monkeypatch.setattr(
        state.PostgresLibraryBrowseRepository,
        "queue_settings_projection_prewarm",
        lambda self: events.append("prewarm"),
    )

    state.invalidate_targeted_library_projections(
        {}, {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://example"}, revision=1, affected_album_keys=("a",),
    )

    assert events == ["invalidate", "prewarm"]


def test_committed_inventory_callbacks_publish_monotonic_revisions(monkeypatch):
    from threading import Event, Thread
    from music_app.services import state

    invalidations = []
    monkeypatch.setattr(state, "invalidate_problematic_albums_payload_cache", lambda _: invalidations.append("problems"))
    monkeypatch.setattr(state, "invalidate_utility_rules_payload_cache", lambda _: invalidations.append("rules"))
    monkeypatch.setattr(state, "invalidate_postgres_utility_projection_cache", lambda **_: invalidations.append("postgres"))
    library_state = {"inventory_mutation_revision": 3, "_view_payload_root_browse_cache": {"old": True}}
    older_committed = Event()
    release_older_callback = Event()
    failures = []

    def delayed_older_publication():
        try:
            older_committed.set()
            assert release_older_callback.wait(2)
            state.invalidate_targeted_library_projections(library_state, {}, revision=4, affected_album_keys=("old",))
        except BaseException as error:
            failures.append(error)

    worker = Thread(target=delayed_older_publication, daemon=True)
    worker.start()
    try:
        assert older_committed.wait(2)
        state.invalidate_targeted_library_projections(library_state, {}, revision=5, affected_album_keys=("new",))
        assert library_state["inventory_mutation_revision"] == 5
        library_state["_view_payload_root_browse_cache"]["since-newer-callback"] = True
    finally:
        release_older_callback.set()
        worker.join(2)
    assert not worker.is_alive()
    assert not failures
    assert library_state["inventory_mutation_revision"] == 5
    assert library_state["_view_payload_root_browse_cache"] == {}
    assert invalidations == ["problems", "rules", "postgres"] * 2


@pytest.fixture
def changing_media_stat(monkeypatch):
    original_stat = Path.stat
    samples = {}
    changing_paths = set()

    def stat_path(path, *args, **kwargs):
        result = original_stat(path, *args, **kwargs)
        if path not in changing_paths:
            return result
        samples[path] = samples.get(path, 0) + 1
        signature = SimpleNamespace(**{
            name: getattr(result, name) for name in dir(result) if name.startswith("st_")
        })
        signature.st_size += samples[path]
        signature.st_mtime_ns += samples[path]
        return signature

    monkeypatch.setattr(Path, "stat", stat_path)
    return changing_paths, samples


def test_targeted_reconciler_does_not_reintroduce_coordinator_rejected_sibling(
    tmp_path, changing_media_stat,
):
    from music_app.services.library_event_coordinator import LibraryEventCoordinator
    from music_app.services.library_reconciliation import LibraryEvent, LibraryEventKind
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    root = tmp_path / "Music"
    album = root / "Artist" / "Album"
    album.mkdir(parents=True)
    ready, changing = album / "01.flac", album / "02.flac"
    ready.write_bytes(b"ready")
    changing.write_bytes(b"still being copied")
    changing_media_stat[0].add(changing)
    parsed, results, requests, problems = [], [], [], []
    repository = RecordingRepository()
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": set()},
        repository=repository,
        root_definitions=[{"id": "main", "path": root}],
        metadata_reader=lambda path: parsed.append(path) or {"path": str(path)},
    )

    def reconcile(request):
        requests.append(request)
        results.append(reconciler.reconcile(request))

    coordinator = LibraryEventCoordinator(
        emit_request=reconcile, emit_problem=problems.append,
        wait=lambda _seconds: None, max_stable_attempts=2,
    )
    try:
        coordinator.accept(LibraryEvent(LibraryEventKind.MODIFIED, "main", ready))
        coordinator.accept(LibraryEvent(LibraryEventKind.MODIFIED, "main", changing))
        coordinator.flush()
    finally:
        coordinator.stop()

    assert requests[0].paths == frozenset({ready})
    assert problems[0].code == "stable_write_unavailable"
    assert parsed == []
    assert repository.calls == []
    assert results[0].health == "stable_write_unavailable"
    assert results[0].revision == 0


@pytest.mark.parametrize("cross_root", [False, True], ids=["same-root", "cross-root"])
def test_targeted_reconciler_rejects_unstable_directory_move_without_partial_deletion(
    tmp_path, changing_media_stat, cross_root,
):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    source_root = tmp_path / "Music"
    destination_root = tmp_path / "Hoard" if cross_root else source_root
    destination_root_id = "hoard" if cross_root else "main"
    source = source_root / "Artist" / "Old Album"
    destination = destination_root / "Artist" / "New Album"
    disc = destination / "Disc 1"
    disc.mkdir(parents=True)
    ready, changing = destination / "01.flac", disc / "02.flac"
    ready.write_bytes(b"ready")
    changing.write_bytes(b"still being copied")
    changing_media_stat[0].add(changing)
    parsed = []
    repository = RecordingRepository()
    roots = [{"id": "main", "path": source_root}]
    if cross_root:
        roots.append({"id": "hoard", "path": destination_root})
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": set()},
        repository=repository, root_definitions=roots,
        metadata_reader=lambda path: parsed.append(path) or {"path": str(path)},
    )
    move = SimpleNamespace(
        source=source, destination=destination, source_root_id="main",
        destination_root_id=destination_root_id, is_directory=True,
    )

    result = reconciler.reconcile(_request(moves=(move,)))

    assert parsed == []
    assert repository.calls == []
    assert result.health == "stable_write_unavailable"
    assert result.revision == 0


def test_targeted_reconciler_samples_expanded_targets_in_shared_rounds_before_it_reserves(tmp_path):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    root = tmp_path / "Music"
    album = root / "Artist" / "Album"
    album.mkdir(parents=True)
    tracks = tuple(album / f"{number:02}.flac" for number in range(1, 9))
    for track in tracks:
        track.write_bytes(b"media")
    samples, waits, parsed = [], [], []
    reservation_held = False
    repository = RecordingRepository()

    class Reservation:
        def release(self):
            nonlocal reservation_held
            reservation_held = False

    def acquire(_keys):
        nonlocal reservation_held
        reservation_held = True
        return Reservation()

    def stat_path(path):
        if not reservation_held:
            assert parsed == []
            samples.append(path)
        return (5, 10)

    def read(path):
        assert reservation_held
        assert len(samples) == 2 * len(tracks)
        parsed.append(path)
        return {"path": str(path)}

    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": set()},
        repository=repository, root_definitions=[{"id": "main", "path": root}],
        metadata_reader=read, reservation_acquirer=acquire,
        stat_path=stat_path, wait=waits.append,
    )

    result = reconciler.reconcile(_request(paths=tracks))

    assert result.health == "healthy"
    assert samples == [*tracks, *tracks]
    assert len(waits) == 1
    assert set(parsed) == set(tracks)
    assert len(repository.calls) == 1
    assert not reservation_held


@pytest.mark.parametrize("failure", [PermissionError, FileNotFoundError])
def test_targeted_reconciler_sampling_failure_preserves_pending_deletions(tmp_path, failure):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    root = tmp_path / "Music"
    track = root / "Artist" / "Album" / "01.flac"
    track.parent.mkdir(parents=True)
    track.write_bytes(b"media")
    repository = RecordingRepository()
    parsed, waits = [], []

    def stat_path(_path):
        raise failure("unavailable during sampling")

    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": set()},
        repository=repository, root_definitions=[{"id": "main", "path": root}],
        metadata_reader=lambda path: parsed.append(path) or {},
        stat_path=stat_path, wait=waits.append, max_stable_attempts=3,
    )

    result = reconciler.reconcile(_request(paths=(track,), deleted_paths=(track.parent / "old.flac",)))

    assert result.health == "stable_write_unavailable"
    assert result.revision == 0
    assert parsed == []
    assert repository.calls == []
    assert len(waits) == 2


def test_targeted_reconciler_stop_cancels_sampling_without_publication(tmp_path):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    root = tmp_path / "Music"
    track = root / "Artist" / "Album" / "01.flac"
    track.parent.mkdir(parents=True)
    track.write_bytes(b"media")
    repository = RecordingRepository()
    samples, parsed, releases = [], [], []
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": set()},
        repository=repository, root_definitions=[{"id": "main", "path": root}],
        metadata_reader=lambda path: parsed.append(path) or {},
        stat_path=lambda path: samples.append(path) or (5, 10),
        wait=lambda _seconds: reconciler.stop(),
        reservation_acquirer=lambda _keys: SimpleNamespace(release=lambda: releases.append(True)),
    )

    result = reconciler.reconcile(_request(paths=(track,)))

    assert result.health == "cancelled"
    assert samples == [track]
    assert parsed == []
    assert repository.calls == []
    assert releases == [], "nothing was reserved yet"
    assert reconciler.reconcile(_request(paths=(track,))).health == "cancelled"
    assert samples == [track]


def test_targeted_reconciler_deletion_only_does_not_sample_media(tmp_path):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    root = tmp_path / "Music"
    repository = RecordingRepository()
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}},
        repository=repository, root_definitions=[{"id": "main", "path": root}],
        stat_path=lambda _path: pytest.fail("deletions must not sample missing files"),
        wait=lambda _seconds: pytest.fail("deletions must not wait for stable writes"),
    )

    result = reconciler.reconcile(_request(deleted_paths=(root / "missing.flac",)))

    assert result.health == "healthy"
    assert repository.calls[0]["deleted_paths"] == (str(root / "missing.flac"),)


class StatefulTargetedRepository(RecordingRepository):
    """Model the production mutation's root-scoped active-path stale exclusion."""

    def __init__(self, active_files):
        super().__init__()
        self.active_files = set(active_files)

    def persist_targeted_inventory_mutation(self, **kwargs):
        result = super().persist_targeted_inventory_mutation(**kwargs)
        active = {
            (entry["library_root_id"], Path(path))
            for path, entry in kwargs["active_file_entries"].items()
        }
        deletions = [
            (kwargs["root_id"], Path(path), False) for path in kwargs["deleted_paths"]
        ] + [
            (kwargs["root_id"], Path(path), True) for path in kwargs["deleted_subtrees"]
        ] + [
            (move["source_root_id"], Path(move["source_path"]), move.get("is_directory", False))
            for move in kwargs["moves"]
        ]
        self.active_files.update(active)
        self.active_files.difference_update({
            item for item in self.active_files - active
            if any(item[0] == root_id and (item[1] == path or subtree and path in item[1].parents)
                   for root_id, path, subtree in deletions)
        })
        return result


@pytest.mark.parametrize("old_directory,delete_directory", [(False, False), (True, False), (True, True)],
                         ids=["old-file", "file-typed-directory-delete", "directory-delete"])
@pytest.mark.parametrize("new_directory", [False, True], ids=["new-file", "new-directory"])
@pytest.mark.parametrize("replacement", ["created", "move", "cross-root-move"])
def test_coalesced_replacement_removes_missing_descendants_and_preserves_live_files(
    tmp_path, old_directory, new_directory, delete_directory, replacement,
):
    import shutil
    from music_app.services.library_event_coordinator import LibraryEventCoordinator
    from music_app.services.library_reconciliation import LibraryEvent, LibraryEventKind
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    root = tmp_path / "Music"
    source_root = tmp_path / "Source" if replacement == "cross-root-move" else root
    source_id = "source" if replacement == "cross-root-move" else "main"
    target = root / "Artist" / "Album.flac"
    source = source_root / "Replacement.flac"

    def populate(path, directory, *, old=False):
        files = (path / "01.flac", path / "02.flac") if directory and old else (
            (path / "01.flac",) if directory else (path,)
        )
        for track in files:
            track.parent.mkdir(parents=True, exist_ok=True)
            track.write_bytes(b"media")

    populate(target, old_directory, old=True)
    if replacement != "created":
        populate(source, new_directory)
    roots = [{"id": "main", "path": root}]
    if source_id != "main":
        roots.append({"id": source_id, "path": source_root})

    def persisted_files():
        return {
            (entry["id"], track.resolve()) for entry in roots
            for track in entry["path"].rglob("*.flac") if track.is_file()
        }

    repository = StatefulTargetedRepository(persisted_files())
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": set()},
        repository=repository, root_definitions=roots, wait=lambda _seconds: None,
        metadata_reader=lambda path: {
            "path": str(path), "album": path.parent.name, "artist": "Artist",
        },
    )
    coordinator = LibraryEventCoordinator(emit_request=reconciler.reconcile, wait=lambda _seconds: None)
    try:
        if old_directory:
            shutil.rmtree(target)
        else:
            target.unlink()
        assert coordinator.accept(LibraryEvent(
            LibraryEventKind.DELETED, "main", target, is_directory=delete_directory,
        ))
        if replacement == "created":
            populate(target, new_directory)
            event = LibraryEvent(LibraryEventKind.CREATED, "main", target, is_directory=new_directory)
        else:
            _rename_when_released(source, target)
            event = LibraryEvent(
                LibraryEventKind.MOVED, source_id, source, destination=target,
                destination_root_id="main", is_directory=new_directory,
            )
        assert coordinator.accept(event)
        coordinator.flush()
        assert repository.active_files == persisted_files()
        assert coordinator._pending_entry_count == 0
    finally:
        coordinator.stop()
        reconciler.stop()


@pytest.mark.parametrize("names", [("Z", "A", "M"), ("A", "Z", "M")], ids=["reverse", "forward"])
@pytest.mark.parametrize("cross_root", [False, True], ids=["same-root", "cross-root"])
@pytest.mark.parametrize("directory", [False, True], ids=["file", "directory"])
@pytest.mark.parametrize("sequence", ["undo", "chain", "replacement", "recreated"])
def test_coalesced_moves_preserve_final_persisted_files(
    tmp_path, names, cross_root, directory, sequence,
):
    from music_app.services.library_event_coordinator import LibraryEventCoordinator
    from music_app.services.library_reconciliation import LibraryEvent, LibraryEventKind
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    roots = {
        name: {"id": name if cross_root else "main", "path": tmp_path / name if cross_root else tmp_path / "Music"}
        for name in names
    }
    locations = [Path(roots[name]["path"]) / "Artist" / name for name in names]
    filenames = ("01.flac", "Disc 1/02.flac") if directory else ("01.flac",)

    def populate(location):
        for filename in filenames:
            track = location / filename
            track.parent.mkdir(parents=True, exist_ok=True)
            track.write_bytes(b"media")

    populate(locations[0])
    if sequence == "replacement":
        populate(locations[2])
    initial = {
        (root["id"], track.resolve()) for root in roots.values()
        for track in Path(root["path"]).rglob("*.flac")
    }
    repository = StatefulTargetedRepository(initial)
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": set()},
        repository=repository, root_definitions=list(roots.values()), wait=lambda _seconds: None,
        metadata_reader=lambda path: {"path": str(path), "album": path.parent.name, "artist": "Artist"},
    )
    coordinator = LibraryEventCoordinator(emit_request=reconciler.reconcile, wait=lambda _seconds: None)

    def move(source_index, destination_index):
        source = locations[source_index] if directory else locations[source_index] / filenames[0]
        destination = locations[destination_index] if directory else locations[destination_index] / filenames[0]
        destination.parent.mkdir(parents=True, exist_ok=True)
        _rename_when_released(source, destination)
        assert coordinator.accept(LibraryEvent(
            LibraryEventKind.MOVED, roots[names[source_index]]["id"], source,
            destination=destination, destination_root_id=roots[names[destination_index]]["id"],
            is_directory=directory,
        ))

    try:
        move(0, 1)
        if sequence == "undo":
            move(1, 0)
        elif sequence == "chain":
            move(1, 2)
        elif sequence == "replacement":
            move(2, 0)
        else:
            populate(locations[0])
            for filename in filenames:
                assert coordinator.accept(LibraryEvent(
                    LibraryEventKind.CREATED, roots[names[0]]["id"], locations[0] / filename,
                ))
        coordinator.flush()
    finally:
        coordinator.stop()
        reconciler.stop()

    expected = {
        (root["id"], track.resolve()) for root in roots.values()
        for track in Path(root["path"]).rglob("*.flac")
    }
    assert repository.active_files == expected
    assert coordinator._pending_entry_count == 0


@pytest.mark.parametrize("directory", [False, True], ids=["file", "directory"])
@pytest.mark.parametrize("failure", ["changing", "unreadable"])
@pytest.mark.parametrize("cross_root", [False, True])
def test_unstable_move_undo_blocks_overlapping_stale_publication(tmp_path, directory, failure, cross_root):
    from music_app.services.library_event_coordinator import LibraryEventCoordinator
    from music_app.services.library_reconciliation import LibraryEvent, LibraryEventKind
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    source_root, destination_root = tmp_path / "Z", tmp_path / "A" if cross_root else tmp_path / "Z"
    source_root_id, destination_root_id = "Z-root", "A-root" if cross_root else "Z-root"
    source, destination = source_root / "Z Album", destination_root / "A Album"
    source.mkdir(parents=True)
    track = source / "01.flac"
    track.write_bytes(b"media")
    if not directory:
        source, destination = track, destination / "01.flac"
    initial = {(source_root_id, track.resolve())}
    repository = StatefulTargetedRepository(initial)
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}}, repository=repository,
        root_definitions=[{"id": source_root_id, "path": source_root}, {"id": destination_root_id, "path": destination_root}],
        wait=lambda _seconds: None,
    )
    problems = []
    samples = 0

    def stat_path(path):
        nonlocal samples
        if path == source:
            if failure == "unreadable":
                raise PermissionError("copy not readable")
            samples += 1
            return (samples, samples)
        return path.stat()

    coordinator = LibraryEventCoordinator(
        emit_request=reconciler.reconcile, emit_problem=problems.append,
        stat_path=stat_path, wait=lambda _seconds: None,
    )
    try:
        coordinator.accept(LibraryEvent(
            LibraryEventKind.MOVED, source_root_id, source, destination=destination,
            destination_root_id=destination_root_id, is_directory=directory,
        ))
        coordinator.accept(LibraryEvent(
            LibraryEventKind.MOVED, destination_root_id, destination, destination=source,
            destination_root_id=source_root_id, is_directory=directory,
        ))
        coordinator.flush()
    finally:
        coordinator.stop()
        reconciler.stop()

    assert repository.calls == []
    assert repository.active_files == initial
    assert {problem.root_id for problem in problems} == {source_root_id, destination_root_id}
    assert {problem.code for problem in problems} == {"stable_write_unavailable"}


def test_preserved_subtree_expands_supported_live_files_inside_atomic_deletion(tmp_path, monkeypatch):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    root = tmp_path / "Music"
    album = root / "Artist" / "Album"
    track = album / "Disc 1" / "01.flac"
    track.parent.mkdir(parents=True)
    track.write_bytes(b"media")
    (album / "note.txt").write_text("note")
    outside = tmp_path / "Outside" / "private.flac"
    outside.parent.mkdir(parents=True)
    outside.write_bytes(b"private")
    (album / "external.flac").symlink_to(outside)
    (album / "external-directory").symlink_to(outside.parent, target_is_directory=True)
    unrelated = root / "Other Artist" / "Unrelated" / "01.flac"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_bytes(b"unrelated")
    original_scandir = os.scandir
    traversed = []

    def scandir(path):
        traversed.append(Path(path).resolve())
        return original_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    missing = album / "old.flac"
    repository = StatefulTargetedRepository({("main", track), ("main", missing)})
    parsed = []
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}}, repository=repository,
        root_definitions=[{"id": "main", "path": root}], wait=lambda _seconds: None,
        metadata_reader=lambda path: parsed.append(path) or {"path": str(path)},
    )

    result = reconciler.reconcile(_request(deleted_subtrees=(album,), preserved_subtrees=(album,)))

    assert result.health == "healthy"
    assert parsed == [track]
    assert repository.active_files == {("main", track)}
    assert len(repository.calls) == 1
    assert traversed and all(path == album or album in path.parents for path in traversed)


def test_preserved_subtree_outside_root_is_rejected_before_expansion(tmp_path):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    root = tmp_path / "Music"
    repository = RecordingRepository()
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}}, repository=repository,
        root_definitions=[{"id": "main", "path": root}],
        metadata_reader=lambda _path: pytest.fail("invalid subtree must not be parsed"),
    )
    reconciler._supported_media_descendants = lambda _path: pytest.fail("invalid subtree must not be expanded")

    result = reconciler.reconcile(_request(deleted_paths=(root / "old.flac",), preserved_subtrees=(tmp_path / "Outside",)))

    assert result.health == "invalid_path"
    assert repository.calls == []


@pytest.mark.parametrize("scope", ["preserved", "moved"])
@pytest.mark.parametrize("nested", [False, True], ids=["root", "child"])
def test_unreadable_reconciliation_subtree_never_publishes_partial_deletion(tmp_path, monkeypatch, scope, nested):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    root = tmp_path / "Music"
    album = root / "Artist" / "Album"
    track = album / "Disc 1" / "01.flac"
    track.parent.mkdir(parents=True)
    track.write_bytes(b"media")
    denied = track.parent if nested else album
    original_scandir = os.scandir

    def scandir(path):
        if Path(path) == denied:
            raise PermissionError("scoped directory unavailable")
        return original_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    repository = RecordingRepository()
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}}, repository=repository,
        root_definitions=[{"id": "main", "path": root}], wait=lambda _seconds: None,
        metadata_reader=lambda _path: pytest.fail("incomplete enumeration must not parse media"),
    )
    request = (
        _request(deleted_subtrees=(album,), preserved_subtrees=(album,))
        if scope == "preserved" else _request(moves=(SimpleNamespace(
            source=root / "Old Album", destination=album, source_root_id="main",
            destination_root_id="main", is_directory=True,
        ),))
    )

    with pytest.raises(PermissionError, match="scoped directory unavailable"):
        reconciler.reconcile(request)

    assert repository.calls == []
def test_targeted_reconciliation_rejects_shared_art_for_multiple_releases_in_one_folder(tmp_path):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    root = tmp_path / "Music"
    folder = root / "Loose tracks"
    folder.mkdir(parents=True)
    first = folder / "first.mp3"
    second = folder / "second.mp3"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    (folder / "AlbumArt_{GUID}_Large.jpg").write_bytes(b"image")
    repository = RecordingRepository()
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".mp3"}, "IMAGE_EXTENSIONS": {".jpg"}},
        repository=repository,
        root_definitions=[{"id": "main", "path": root, "category": "main_library_roots"}],
        metadata_reader=lambda path: {
            "path": str(path), "album": f"{path.stem} album",
            "album_artist": f"{path.stem} artist", "artist": f"{path.stem} artist",
            "title": path.stem, "mtime": path.stat().st_mtime, "size": path.stat().st_size,
        },
    )

    reconciler.reconcile(_request(paths=(first,)))

    entries = repository.calls[0]["active_file_entries"]
    assert set(entries) == {str(first), str(second)}
    assert all(entry["cover_path"] is None for entry in entries.values())




def test_catch_up_defers_without_publishing_when_a_full_scan_starts_midway(tmp_path):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    root = tmp_path / "Music"
    tracks = [root / "Owner" / "Album" / f"0{index}.flac" for index in range(3)]
    for track in tracks:
        track.parent.mkdir(parents=True, exist_ok=True)
        track.write_bytes(b"audio")
    roots = [{"id": "main", "path": str(root), "category": "main_library_roots"}]
    repository = RecordingRepository()
    read = []
    scan_started = False

    def read_metadata(path):
        nonlocal scan_started
        read.append(path)
        scan_started = True  # the startup repair scan begins after the first file
        return {"path": str(path), "album": "Album", "album_artist": "Owner", "artist": "Owner", "title": path.stem}

    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}}, repository=repository, root_definitions=roots,
        metadata_reader=read_metadata, stat_path=lambda path: path.stat(), wait=lambda _seconds: None,
    )
    result = reconciler.reconcile(
        _request(paths=(root,), deleted_subtrees=(root,)),
        interrupted=lambda: scan_started,
    )

    assert result.health == "deferred"
    assert len(read) == 1
    assert repository.calls == []


def test_targeted_projection_invalidation_patches_problematic_files_by_complete_paths(monkeypatch):
    """Owner (11-18): each watcher pass dropped the whole Problematic Files list (94 s rebuild)."""
    from music_app.services import state

    events: list[object] = []
    monkeypatch.setattr(state, "queue_journaled_relation_drain", lambda config: None)
    monkeypatch.setattr(state, "invalidate_problematic_albums_payload_cache",
                        lambda _state, include_postgres=True: events.append(("problems", include_postgres)))
    monkeypatch.setattr(state, "invalidate_utility_rules_payload_cache",
                        lambda _state, include_postgres=True: events.append(("rules", include_postgres)))
    monkeypatch.setattr(state, "invalidate_postgres_utility_projection_cache",
                        lambda **kwargs: events.append(("drop", kwargs)))
    monkeypatch.setattr(state, "refresh_postgres_utility_projections_after_edit",
                        lambda config, **kwargs: events.append(("patch", kwargs)))
    monkeypatch.setattr(state, "library_browse_postgres_is_effective", lambda config: False)

    state.invalidate_targeted_library_projections(
        {}, {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://example"}, revision=2,
        affected_album_keys=("artist::album",), track_paths=("C:/Music/Artist/Album/01.flac",),
    )

    assert events == [("problems", False), ("rules", False),
                      ("patch", {"track_paths": ("C:/Music/Artist/Album/01.flac",)})]


class _FolderCountWrites:
    """The folder file count write (one statement per pass), counted."""

    def __init__(self, counts):
        self._counts, self.paths, self.changes = counts, [], []

    def __call__(self, _url):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def execute(self, _query, params):
        self._counts.count("sql_statements")
        self.paths.append(list(params["paths"]))
        self.changes.append(dict(zip(params["change_paths"], zip(params["change_audio"], params["change_other"]))))


def test_targeted_reconcile_contract_reads_only_the_event_album_at_production_library_size(tmp_path, monkeypatch):
    """A watcher event never does library-scale work. Owner (2026-11-21): the pass patches the
    event album in place (its relation facts included), so it may read that album's files more
    than once, but every file it opens belongs to the event album and the counts are the same
    at 20 and 1,000 albums. The event's own file count change reaches its folder's stored audio and
    other file counts (migration 0362, owner 2026-12-08) in one statement, with no folder listed for it."""
    import builtins
    import os

    from music_app.services import metadata
    from music_app.services.folder_file_counts import FolderFileCountStore
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler
    from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    opened: list[Path] = []

    def recording(open_function):
        def record(target, *args, **kwargs):
            if isinstance(target, (str, os.PathLike)):
                opened.append(Path(target))
            return open_function(target, *args, **kwargs)
        return record

    original_path_open = Path.open
    monkeypatch.setattr(builtins, "open", recording(builtins.open))
    monkeypatch.setattr(Path, "open", lambda self, *args, **kwargs: (opened.append(self), original_path_open(self, *args, **kwargs))[1])

    def run(album_count: int) -> OperationCounts:
        root = tmp_path / f"Music-{album_count}"
        for index in range(album_count):
            sibling = root / f"Artist {index:04d}" / "Album"
            sibling.mkdir(parents=True)
            (sibling / "01.flac").write_bytes(b"sibling")
            (sibling / "cover.jpg").write_bytes(b"sibling cover")
        album = root / "Broadcast" / "Tender Buttons"
        album.mkdir(parents=True)
        requested = album / "01.flac"
        requested.write_bytes(b"one")
        (album / "02.flac").write_bytes(b"two")
        (album / "cover.jpg").write_bytes(b"cover")
        repository = RecordingRepository()
        opened.clear()  # only the reconcile's own reads, not the fixture's writes
        counts = OperationCounts()
        folder_writes = _FolderCountWrites(counts)
        config = {"SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": {".jpg"},
                  "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}
        with count_filesystem_and_media(monkeypatch, counts, media_modules=(metadata,)):
            reconciler = TargetedLibraryReconciler(
                config,
                repository=repository,
                root_definitions=[{"id": "main", "path": root, "category": "main_library_roots"}],
                stable_sample_interval=0,
                folder_file_counts=FolderFileCountStore(config, connect=folder_writes),
            )
            reconciler.reconcile(_request(paths=(requested,), file_count_changes=((requested, 1),)))
        assert set(repository.calls[0]["active_file_entries"]) == {str(requested), str(album / "02.flac")}
        assert folder_writes.paths == [[]]
        assert folder_writes.changes == [{str(requested): (1, 0)}]
        # Every file read is the event album's own; no sibling album is opened.
        assert opened and all(path.resolve().is_relative_to(album.resolve()) for path in opened), opened
        assert len(set(opened)) <= 3, opened
        return counts

    small, production = measure_scale_pair(
        interaction_id="py:services/targeted_library_reconciliation.py#TargetedLibraryReconciler.reconcile",
        small=20,
        large=1_000,
        run=run,
        budgets={"filesystem_enumerations": 1, "stat_calls": 36, "open_calls": 5, "media_parses": 2,
                 "sql_statements": 1},
        growth=("stat_calls", 0),
    )
    assert small == production
    assert small.open_calls == production.open_calls


def _catch_up_root(root: Path, album_count: int) -> list[Path]:
    files = []
    for album in range(album_count):
        for track in (1, 2):
            path = root / "Catch Up" / f"Album {album:02d}" / f"{track:02d}.mp3"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"media")
            files.append(path)
    return files


def _catch_up_reconciler(root: Path, parsed: list[Path]):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    def read(path: Path) -> dict[str, object]:
        parsed.append(path)
        return {
            "path": str(path), "album": path.parent.name, "album_artist": "Catch Up", "artist": "Catch Up",
            "title": path.stem, "track_number": int(path.stem), "disc_number": 1, "mtime": 1.0, "size": 5,
        }

    return TargetedLibraryReconciler(
        {"IMAGE_EXTENSIONS": {".jpg"}, "SUPPORTED_EXTENSIONS": {".mp3"}},
        repository=RecordingRepository(),
        root_definitions=[{"id": "main", "path": root, "category": "main_library_roots"}],
        metadata_reader=read,
        stable_sample_interval=0,
    )


def _counting_resolve(monkeypatch, counted):
    """Counts Path.resolve calls per resolved path string."""
    import pathlib

    original = pathlib.Path.resolve

    def resolve(self, strict=False):
        counted.append(str(self))
        return original(self, strict=strict)

    monkeypatch.setattr(pathlib.Path, "resolve", resolve)


def test_whole_root_catch_up_resolves_the_root_a_constant_number_of_times(tmp_path, monkeypatch):
    """A catch-up after an unclean restart re-reads the whole root. Resolving the root once per
    path (four times per file on Windows, each a filesystem call) kept the reconciliation thread
    busy for minutes on a 160k-file library while searches waited for the GIL."""
    root_resolutions = {}
    for album_count in (2, 12):
        root = tmp_path / f"Music {album_count}"
        files = _catch_up_root(root, album_count)
        parsed, counted = [], []
        _counting_resolve(monkeypatch, counted)
        result = _catch_up_reconciler(root, parsed).reconcile(
            _request(paths=(root,), deleted_subtrees=(root,)),
        )
        monkeypatch.undo()
        assert result.health == "healthy"
        assert sorted(parsed) == sorted(files)
        root_resolutions[album_count] = counted.count(str(root))

    assert root_resolutions[2] == root_resolutions[12], f"root resolved per path: {root_resolutions}"
    # The root definition once, plus the request's own two root paths (the target and the
    # deleted subtree) checked once each.
    assert root_resolutions[12] == 3, f"root resolved more than once per pass: {root_resolutions}"


def test_whole_root_catch_up_yields_to_a_running_scan_before_preparing_every_path(tmp_path, monkeypatch):
    """A running scan re-reads every root, so a catch-up yields to it ("deferred") and retries
    after it. It checked only between file reads, after preparing every path of the root, and
    so ran on beside the scan for minutes."""
    root = tmp_path / "Music"
    files = _catch_up_root(root, 12)
    parsed, counted, checks = [], [], []

    def scan_starts_after_the_first_check() -> bool:
        checks.append(True)
        return len(checks) > 1

    _counting_resolve(monkeypatch, counted)
    result = _catch_up_reconciler(root, parsed).reconcile(
        _request(paths=(root,), deleted_subtrees=(root,)),
        interrupted=scan_starts_after_the_first_check,
    )
    monkeypatch.undo()

    assert result.health == "deferred"
    assert parsed == []
    file_resolutions = sum(1 for value in counted if value in {str(path) for path in files})
    assert file_resolutions <= 2, (
        f"prepared {file_resolutions} file resolutions for {len(files)} files after the scan started"
    )


def test_a_catch_up_interrupted_during_its_root_walk_never_publishes_the_root_as_deleted(tmp_path):
    """The catch-up names the whole root as a deleted subtree and re-adds what it finds. A walk
    cut short by a scan that then ended must defer, not publish an empty root."""
    root = tmp_path / "Music"
    _catch_up_root(root, 3)
    parsed = []
    answers = iter([False, True])  # no scan at the start; one starts during the walk, then ends
    reconciler = _catch_up_reconciler(root, parsed)

    result = reconciler.reconcile(
        _request(paths=(root,), deleted_subtrees=(root,)),
        interrupted=lambda: next(answers, False),
    )

    assert result.health == "deferred"
    assert reconciler._repository.calls == [], "an interrupted walk published the root as deleted"


@pytest.mark.skipif(os.name != "nt", reason="A junction is a Windows mount of another folder.")
def _walk_while_a_folder_goes(root, monkeypatch, gone, *, error=None):
    """A root catch-up whose walk has listed ``gone`` and opens it when it was just removed (or ``error`` holds)."""
    original_scandir = os.scandir

    def scandir(path):
        if Path(path) == gone:
            if error is not None:
                raise error("folder not readable")
            monkeypatch.setattr(os, "scandir", original_scandir)  # rmtree lists folders with it too
            shutil.rmtree(gone)
        return original_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    reconciler = _catch_up_reconciler(root, [])
    return reconciler, lambda: reconciler.reconcile(_request(paths=(root,), deleted_subtrees=(root,)))


@pytest.mark.parametrize("gone", ["", "cover_variants", "cover_variants/65", "v1", "v1/cover_variants/65"])
def test_an_app_folder_the_preview_move_removed_does_not_fail_the_catch_up(tmp_path, monkeypatch, gone):
    """The preview move removes each preview folder it empties and their parents, also while a catch-up walks the
    library. The failed catch-up marked the root unhealthy, which holds back every deletion (run 52073130299)."""
    root = tmp_path / "Music"
    tracks = _catch_up_root(root, 2)
    app_folder = tracks[0].parent / ".album-haven"
    for cache in ("cover_variants", "v1/cover_variants"):
        (app_folder / cache / "65").mkdir(parents=True)
        (app_folder / cache / "65" / "preview.webp").write_bytes(b"preview")
    reconciler, catch_up = _walk_while_a_folder_goes(root, monkeypatch, app_folder / gone)
    readings = []
    reconciler._folder_file_counts = SimpleNamespace(
        available=True, record_request=lambda _request, reading=None: readings.append(reading),
    )

    result = catch_up()

    assert not (app_folder / gone).exists()
    assert result.health == "healthy"
    assert sorted(result.active_track_paths) == sorted(str(track) for track in tracks)
    assert len(reconciler._repository.calls) == 1
    # Only what is still there is counted, and the root's older rows (the removed folder's too) are replaced.
    assert set(readings[0].counts) == {str(root), *(str(folder) for folder in root.rglob("*") if folder.is_dir())}
    assert set(readings[0].replaced) == {str(root)}


@pytest.mark.parametrize("folder, error", [
    ("Album 00", None),  # an album's own folder: a drive that went away looks the same
    ("Album 00/.album-haven-extra", None),
    ("Album 00/.album-haven", PermissionError),
    ("Album 00/.album-haven/cover_variants/65", PermissionError),
])
def test_any_other_folder_the_walk_cannot_open_marks_the_root_unhealthy(tmp_path, monkeypatch, caplog, folder, error):
    from music_app.services.targeted_reconciliation_scheduler import TargetedReconciliationScheduler

    root = tmp_path / "Music"
    tracks = _catch_up_root(root, 2)
    unopened = root / "Catch Up" / folder
    unopened.mkdir(parents=True, exist_ok=True)
    # Another album's app folder is there throughout; it changes nothing.
    (tracks[-1].parent / ".album-haven" / "cover_variants" / "65").mkdir(parents=True)
    reconciler, catch_up = _walk_while_a_folder_goes(root, monkeypatch, unopened, error=error)
    problems = []
    recovered = []
    scheduler = TargetedReconciliationScheduler(
        reconcile=reconciler.reconcile, catch_up=lambda _root_ids: catch_up(),
        record_problem=lambda problem: problems.append((problem.code, problem.root_id)),
        clear_recovered=recovered.append,
    )
    try:
        scheduler.request_catch_up(frozenset({"main"}))
        assert scheduler.wait_for_idle(timeout=30)
    finally:
        scheduler.shutdown(wait=True, timeout=30)

    assert [record.exc_info[0] for record in caplog.records if record.exc_info] == [error or FileNotFoundError]
    assert problems == [("reconciliation_failed", "main")]
    assert recovered == []
    assert reconciler._repository.calls == [], "an incomplete walk published deletions"


def test_an_album_folder_that_is_a_junction_onto_another_drive_is_read_at_its_library_path(tmp_path):
    """FTC-LIBROOTS-021: a Re-scan once the drive is back restores the album where the library has it."""
    import _winapi

    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    root = tmp_path / "Music"
    drive = tmp_path / "Drive" / "Album"
    drive.mkdir(parents=True)
    (drive / "01.flac").write_bytes(b"media")
    album = root / "Artist" / "Album"
    album.parent.mkdir(parents=True)
    _winapi.CreateJunction(str(drive), str(album))
    repository = RecordingRepository()
    parsed = []
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}}, repository=repository,
        root_definitions=[{"id": "main", "path": root}], wait=lambda _seconds: None,
        metadata_reader=lambda path: parsed.append(path) or {"path": str(path)},
    )

    result = reconciler.reconcile(_request(paths=(album,), deleted_subtrees=(album,)))

    assert result.health == "healthy"
    library_track = Path(os.path.abspath(album / "01.flac"))
    assert parsed == [library_track]
    assert set(repository.calls[0]["active_file_entries"]) == {str(library_track)}


def test_a_root_added_in_settings_publishes_without_waiting_for_stable_writes(tmp_path):
    # Owner, 2026-12-01: no watcher event says a newly added root's files are being written; a watcher event
    # still waits for stable sizes.
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    root = tmp_path / "Hoard"
    track = root / "Album" / "01.flac"
    track.parent.mkdir(parents=True)
    track.write_bytes(b"one")
    roots = [{"id": "hoard", "path": str(root), "category": "hoarding_library_roots"}]
    waits, sizes = [], iter(range(1, 100))
    repository = RecordingRepository()
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}}, repository=repository, root_definitions=roots,
        metadata_reader=lambda path: {"path": str(path), "album": "Album", "album_artist": "A", "artist": "A", "title": "1"},
        stat_path=lambda _path: SimpleNamespace(st_size=next(sizes), st_mtime_ns=1), wait=waits.append,
    )
    request = _request(root_id="hoard", paths=(track.parent,), deleted_subtrees=(track.parent,))

    assert reconciler.reconcile(request).health == "stable_write_unavailable"  # a watcher event: sizes keep moving
    waited = len(waits)
    result = reconciler.reconcile(request, require_stable_writes=False)

    assert result.health != "stable_write_unavailable" and len(waits) == waited
    assert set(repository.calls[-1]["active_file_entries"]) == {str(track)}


def _stored_entry(path: Path, *, mtime: float | None = None) -> dict[str, object]:
    from music_app.services.metadata import FILE_METADATA_SCHEMA_VERSION

    stat = path.stat()
    return {"path": str(path), "mtime": stat.st_mtime if mtime is None else mtime, "size": stat.st_size,
            "title": path.stem, "album": "Tender Buttons", "album_artist": "Broadcast", "artist": "Broadcast",
            "artists": ["Broadcast"], "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION, "release_date": None,
            "compilation_tag": None}


def _worker_watch_reconciler(tmp_path, *, stale: str = ""):
    """An album whose stored rows already hold what is on disk (the app's own save published them), except the
    file named by `stale`, whose stored mtime is older."""
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    root = tmp_path / "Music"
    album = root / "Broadcast" / "Tender Buttons"
    album.mkdir(parents=True)
    for name in ("01.flac", "02.flac"):
        (album / name).write_bytes(name.encode())

    class StoredRepository(RecordingRepository):
        def load_file_entries(self, paths):
            return {str(path): _stored_entry(Path(path), mtime=1.0 if Path(path).name == stale else None)
                    for path in paths}

    read_paths: list[Path] = []
    repository = StoredRepository()
    reconciler = TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": set()},
        repository=repository,
        root_definitions=[{"id": "main", "path": root, "category": "main_library_roots"}],
        metadata_reader=lambda path: read_paths.append(path) or _stored_entry(path),
        wait=lambda _seconds: None,
    )
    return reconciler, repository, read_paths, album


def test_a_catch_up_asks_for_chosen_covers_only_when_it_publishes(tmp_path, monkeypatch):
    """Its read is the entries' own. The publication looks for the covers of the files it changes; an idle catch-up,
    which has none, asks nothing."""
    reconciler, repository, read_paths, album = _worker_watch_reconciler(tmp_path, stale="01.flac")
    stored_at_first, published, loaded = repository.load_file_entries, {}, []
    monkeypatch.setattr(repository, "load_file_entries", lambda paths: loaded.append(set(paths)) or {
        **stored_at_first(paths), **{path: entry for path, entry in published.items() if path in paths}})
    monkeypatch.setattr(repository, "load_folder_entries", lambda *_args, **_options: pytest.fail("asked for covers"))
    monkeypatch.setattr(repository, "load_subtree_files_to_mark_missing", lambda *_args: (), raising=False)

    def catch_up():
        return reconciler.reconcile(_request(paths=(album,), deleted_subtrees=(album,)), reuse_unchanged_entries=True,
                                    publish_only_changes=True, require_stable_writes=False)

    catch_up()
    assert read_paths == [album / "01.flac"]
    [publication] = repository.calls
    assert publication["touches_user_covers"] is True
    published.update(publication["active_file_entries"])

    catch_up()
    assert len(repository.calls) == 1 and read_paths == [album / "01.flac"], "the second catch-up was not idle"
    assert loaded == [{str(album / "01.flac"), str(album / "02.flac")}] * 2


def test_a_watcher_event_for_an_already_published_write_publishes_nothing(tmp_path):
    """Background worker slice 5: the worker's watcher cannot see web's in-process save suppression, so an event
    the app's own save caused finds every file's stored size and mtime already current and publishes nothing."""
    reconciler, repository, read_paths, album = _worker_watch_reconciler(tmp_path)

    result = reconciler.reconcile(_request(paths=(album / "01.flac",)), reuse_unchanged_entries=True,
                                  publish_unchanged=False, require_stable_writes=False)

    assert (result.revision, result.affected_album_keys, result.health) == (0, (), "unchanged")
    assert read_paths == []
    assert repository.calls == []


def test_a_watcher_event_for_a_changed_file_still_reads_and_publishes_it(tmp_path):
    """A failed save (or a write by another program) leaves the stored row behind the file: that file is read and
    the album is published as before."""
    reconciler, repository, read_paths, album = _worker_watch_reconciler(tmp_path, stale="02.flac")

    result = reconciler.reconcile(_request(paths=(album / "02.flac",)), reuse_unchanged_entries=True,
                                  publish_unchanged=False, require_stable_writes=False)

    assert result.revision == 12
    assert [path.name for path in read_paths] == ["02.flac"]
    assert set(repository.calls[0]["active_file_entries"]) == {str(album / "01.flac"), str(album / "02.flac")}


def test_a_watcher_deletion_publishes_even_when_every_remaining_file_is_unchanged(tmp_path):
    reconciler, repository, _read_paths, album = _worker_watch_reconciler(tmp_path)

    result = reconciler.reconcile(_request(paths=(album / "01.flac",), deleted_paths=(album / "03.flac",)),
                                  reuse_unchanged_entries=True, publish_unchanged=False, require_stable_writes=False)

    assert result.revision == 12
    assert repository.calls[0]["deleted_paths"] == (str(album / "03.flac"),)
