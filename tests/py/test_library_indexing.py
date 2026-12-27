from __future__ import annotations

import hashlib
import inspect
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from music_app.services import library
from music_app.services import library_indexing
from music_app.services.metadata import FILE_METADATA_SCHEMA_VERSION


@pytest.mark.parametrize("busy, expected", [(True, [0.001, 0.001]), (False, [0, 0])])
def test_cooperative_scan_yield_releases_request_threads_at_bounded_intervals(monkeypatch, busy, expected):
    # Measured 2026-12-02: a timed sleep is about 1.5 ms on Windows; with nobody browsing it only switches threads.
    sleeps: list[float] = []
    monkeypatch.setattr(library_indexing.time, "sleep", sleeps.append)
    monkeypatch.setattr(library_indexing.foreground_requests, "busy", lambda: busy)

    library_indexing._cooperative_scan_yield(4)
    library_indexing._cooperative_scan_yield(5)
    library_indexing._cooperative_scan_yield(10)

    assert sleeps == expected


def test_ordered_scan_metadata_entries_read_each_disk_sequentially_and_disks_in_parallel(
    tmp_path: Path,
    monkeypatch,
):
    paths = [tmp_path / f"{index:02d}.mp3" for index in range(4)]
    file_stats = [
        (path, SimpleNamespace(st_mtime=1.0, st_size=1))
        for path in paths
    ]
    disk_of = {path: ("usb-a" if int(path.stem) % 2 == 0 else "usb-b") for path in paths}
    barrier = threading.Barrier(2)
    lock = threading.Lock()
    active_by_disk = {"usb-a": 0, "usb-b": 0}
    peak_by_disk = {"usb-a": 0, "usb-b": 0}
    peak_reads = 0
    completion_order = []

    def read_metadata(path):
        nonlocal peak_reads
        disk = disk_of[path]
        with lock:
            active_by_disk[disk] += 1
            peak_by_disk[disk] = max(peak_by_disk[disk], active_by_disk[disk])
            peak_reads = max(peak_reads, sum(active_by_disk.values()))
        if int(path.stem) < 2:
            barrier.wait(timeout=2)
        time.sleep((4 - int(path.stem)) * 0.03)
        with lock:
            completion_order.append(path.name)
            active_by_disk[disk] -= 1
        return {"path": str(path), "title": path.stem}

    monkeypatch.setattr(library_indexing, "read_metadata_for_file", read_metadata)

    entries = list(
        library_indexing._ordered_scan_metadata_entries(
            {"scan_generation": 7, "scan_in_progress": True},
            file_stats,
            {},
            expected_scan_generation=7,
            disk_key_for=disk_of.__getitem__,
        )
    )

    # One reader per disk: never two reads on one disk, two disks at once.
    assert peak_by_disk == {"usb-a": 1, "usb-b": 1}
    assert peak_reads == 2
    assert completion_order != [path.name for path in paths]
    assert [path for path, _stat, _existing, _entry, _read in entries] == paths
    assert [entry["title"] for _path, _stat, _existing, entry, _read in entries] == [
        path.stem for path in paths
    ]
    assert all(read for _path, _stat, _existing, _entry, read in entries)


def test_iter_scandir_entries_reports_directory_read_failure_with_path_and_error(
    tmp_path: Path,
    monkeypatch,
):
    root = tmp_path / "Unreadable Library"
    failures = []

    def fail_scandir(path):
        assert path == root
        raise PermissionError("directory access denied")

    monkeypatch.setattr(library_indexing.os, "scandir", fail_scandir)

    entries = list(
        library_indexing._iter_scandir_entries(
            root,
            record_file_error=lambda action, **fields: failures.append({
                "action": action,
                **fields,
            }),
        )
    )

    assert entries == []
    assert failures == [{
        "action": "Library directory read failed",
        "path": str(root),
        "error": "directory access denied",
        "error_type": "PermissionError",
    }]


def test_iter_scandir_entries_retries_a_transient_device_reset(tmp_path: Path, monkeypatch):
    # sandbox2 2026-11-04: the N: USB disk reset mid-scan and whole subtrees
    # were skipped. A transient device error is retried before it is recorded.
    root = tmp_path / "Library"
    root.mkdir()
    (root / "01.flac").write_bytes(b"media")
    real_scandir = library_indexing.os.scandir
    calls = []
    failures = []

    def flaky_scandir(path):
        calls.append(path)
        if len(calls) <= 2:
            raise OSError(5, "The I/O device reported an I/O error")
        return real_scandir(path)

    monkeypatch.setattr(library_indexing, "_TRANSIENT_DIRECTORY_RETRY_DELAYS_SECONDS", (0.0, 0.0, 0.0))
    monkeypatch.setattr(library_indexing.os, "scandir", flaky_scandir)

    entries = list(library_indexing._iter_scandir_entries(
        root, record_file_error=lambda action, **fields: failures.append(action),
    ))

    assert [entry.name for entry in entries] == ["01.flac"]
    assert failures == [] and len(calls) == 3


def test_iter_scandir_entries_reports_directory_entry_inspection_failure(
    tmp_path: Path,
    monkeypatch,
):
    root = tmp_path / "Library"
    blocked_path = root / "blocked"
    failures = []

    class FailingEntry:
        name = blocked_path.name
        path = str(blocked_path)

        @staticmethod
        def is_dir(*, follow_symlinks):
            assert follow_symlinks is False
            raise PermissionError("entry attributes unavailable")

    class ScanContext:
        def __enter__(self):
            return iter([FailingEntry()])

        def __exit__(self, exc_type, exc, traceback):
            return False

    monkeypatch.setattr(library_indexing.os, "scandir", lambda _path: ScanContext())

    entries = list(
        library_indexing._iter_scandir_entries(
            root,
            record_file_error=lambda action, **fields: failures.append({
                "action": action,
                **fields,
            }),
        )
    )

    assert entries == []
    assert failures == [{
        "action": "Library directory entry inspection failed",
        "path": str(blocked_path),
        "error": "entry attributes unavailable",
        "error_type": "PermissionError",
    }]


def test_cached_cover_metadata_reports_file_inspection_failure(tmp_path: Path):
    missing_cover = tmp_path / "missing-cover.jpg"
    entry = {"cover_path": str(missing_cover)}
    cover_metadata_cache = {}
    failures = []

    library_indexing._apply_cached_local_cover_metadata(
        entry,
        cover_metadata_cache=cover_metadata_cache,
        record_file_error=lambda action, **fields: failures.append({
            "action": action,
            **fields,
        }),
    )

    assert entry["local_cover_width"] is None
    assert entry["local_cover_height"] is None
    assert entry["cover_revision"] is None
    assert failures == [{
        "action": "Library cover file inspection failed",
        "path": str(missing_cover),
        "error": str(missing_cover),
        "error_type": "FileNotFoundError",
    }]


def test_cached_cover_metadata_reports_corrupt_image_decode_failure(tmp_path: Path):
    corrupt_cover = tmp_path / "corrupt-cover.jpg"
    corrupt_cover.write_bytes(b"not-an-image")
    entry = {"cover_path": str(corrupt_cover)}
    failures = []

    library_indexing._apply_cached_local_cover_metadata(
        entry,
        cover_metadata_cache={},
        record_file_error=lambda action, **fields: failures.append({
            "action": action,
            **fields,
        }),
    )

    assert entry["local_cover_width"] is None
    assert entry["local_cover_height"] is None
    assert failures
    assert failures[0]["action"] == "Library cover image decode failed"
    assert failures[0]["path"] == str(corrupt_cover)
    assert failures[0]["error"]
    assert failures[0]["error_type"]


def test_discover_music_files_reports_candidate_stat_failure_with_file_metadata(
    tmp_path: Path,
    monkeypatch,
):
    root = tmp_path / "Library"
    track_path = root / "Artist" / "Album" / "blocked.mp3"
    failures = []

    class FailingEntry:
        name = track_path.name
        path = str(track_path)

        @staticmethod
        def is_dir(*, follow_symlinks):
            assert follow_symlinks is False
            return False

        @staticmethod
        def stat(*, follow_symlinks):
            assert follow_symlinks is False
            raise OSError("file attributes unavailable")

    class ScanContext:
        def __enter__(self):
            return iter([FailingEntry()])

        def __exit__(self, exc_type, exc, traceback):
            return False

    monkeypatch.setattr(library_indexing.os, "scandir", lambda path: ScanContext())

    discovered, album_folder_count, total_bytes = (
        library_indexing._discover_music_files_with_stats(
            {},
            roots=[root],
            supported_extensions={".mp3"},
            expected_scan_generation=None,
            record_file_error=lambda action, **fields: failures.append({
                "action": action,
                **fields,
            }),
        )
    )

    assert discovered == []
    assert album_folder_count == 0
    assert total_bytes == 0
    assert failures == [{
        "action": "Library candidate file stat failed",
        "path": str(track_path),
        "error": "file attributes unavailable",
        "error_type": "OSError",
    }]


def test_ordered_scan_metadata_entries_reports_file_read_failure_before_reraising(
    tmp_path: Path,
    monkeypatch,
):
    track_path = tmp_path / "Artist" / "Album" / "unreadable.mp3"
    failures = []
    file_stats = [(track_path, SimpleNamespace(st_mtime=1.0, st_size=10))]

    def fail_metadata_read(path):
        assert path == track_path
        raise PermissionError("audio file read denied")

    monkeypatch.setattr(library_indexing, "read_metadata_for_file", fail_metadata_read)

    with pytest.raises(PermissionError, match="audio file read denied"):
        list(
            library_indexing._ordered_scan_metadata_entries(
                {"scan_generation": 4, "scan_in_progress": True},
                file_stats,
                {},
                expected_scan_generation=4,
                record_file_error=lambda action, **fields: failures.append({
                    "action": action,
                    **fields,
                }),
            )
        )

    assert failures == [{
        "action": "Library metadata read failed",
        "path": str(track_path),
        "error": "audio file read denied",
        "error_type": "PermissionError",
    }]


def test_estimate_scan_remaining_seconds_uses_blended_progress_and_smoothing():
    early_eta = library_indexing._estimate_scan_remaining_seconds(
        elapsed_seconds=2.0,
        processed=8,
        total=100,
        bytes_processed=8_000,
        total_bytes=100_000,
        samples=[(100.0, 0, 0, 0.0), (102.0, 8, 8_000, 0.08)],
        previous_eta_seconds=0.0,
    )
    assert early_eta == 0.0

    first_eta = library_indexing._estimate_scan_remaining_seconds(
        elapsed_seconds=8.0,
        processed=20,
        total=100,
        bytes_processed=10_000,
        total_bytes=100_000,
        samples=[(100.0, 0, 0, 0.0), (108.0, 20, 10_000, 0.17)],
        previous_eta_seconds=0.0,
    )
    assert round(first_eta, 2) == 39.06

    smoothed_eta = library_indexing._estimate_scan_remaining_seconds(
        elapsed_seconds=10.0,
        processed=24,
        total=100,
        bytes_processed=12_000,
        total_bytes=100_000,
        samples=[(102.0, 4, 2_000, 0.03), (110.0, 24, 12_000, 0.2)],
        previous_eta_seconds=first_eta,
    )
    assert round(smoothed_eta, 2) == 38.61
    assert smoothed_eta < first_eta


def test_scan_library_file_cache_reuses_unchanged_cached_entry(tmp_path: Path, monkeypatch):
    album_root = tmp_path / "Artist" / "Album"
    album_root.mkdir(parents=True)
    track_path = album_root / "song.mp3"
    cover_path = album_root / "cover.jpg"
    track_path.write_bytes(b"track")
    cover_path.write_bytes(b"cover")

    stat = track_path.stat()
    existing_entry = {
        "path": str(track_path),
        "title": track_path.stem,
        "album": "Album",
        "artist": "Artist",
        "album_artist": "Artist",
        "track_number": None,
        "disc_number": None,
        "disc_number_raw": None,
        "year": 2000,
        "release_date": "2000-01-01",
        "embedded_cue": None,
        "codec": None, "bitrate": None, "sample_rate": None, "bit_depth": None,
        "edition": "",
        "album_rating": 0,
        "duration_seconds": 180,
        "mtime": stat.st_mtime,
        "size": stat.st_size,
        "cover_path": str(cover_path),
        "remote_cover_url": "https://example.test/cover.jpg",
        "compilation_tag": None,
        "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION,
    }
    library_state = {"file_cache": {str(track_path): existing_entry}}

    metadata_calls = []
    override_calls = []
    monkeypatch.setattr(
        library_indexing,
        "read_metadata_for_file",
        lambda path: metadata_calls.append(path) or {
            "path": str(path),
            "title": path.stem,
            "album": "Album",
            "artist": "Artist",
            "album_artist": "Artist",
            "track_number": None,
            "disc_number": None,
            "disc_number_raw": None,
            "year": 2000,
            "release_date": "2000-01-01",
            "edition": "",
            "album_rating": 0,
            "duration_seconds": 180,
            "mtime": path.stat().st_mtime,
            "size": path.stat().st_size,
            "cover_path": str(cover_path),
        },
    )
    monkeypatch.setattr(
        library_indexing,
        "apply_exception_override",
        lambda entry, overrides: override_calls.append((dict(entry), dict(overrides))),
    )

    updated_file_cache, _ = library_indexing.scan_library_file_cache(
        library_state,
        roots=[tmp_path],
        supported_extensions={".mp3"},
        image_extensions={".jpg"},
        exception_overrides={},
    )

    assert metadata_calls == []
    assert override_calls == [(existing_entry, {})]
    assert updated_file_cache[str(track_path)]["remote_cover_url"] == "https://example.test/cover.jpg"
    assert library_state["scan_total"] == 1
    assert library_state["scan_processed"] == 1
    assert library_state["scan_current_path"] == ""


def test_scan_library_file_cache_preserves_remote_cover_fields_when_reindexing(tmp_path: Path, monkeypatch):
    album_root = tmp_path / "Artist" / "Album"
    album_root.mkdir(parents=True)
    track_path = album_root / "song.mp3"
    cover_path = album_root / "cover.jpg"
    track_path.write_bytes(b"track")
    cover_path.write_bytes(b"cover")

    library_state = {
        "file_cache": {
            str(track_path): {
                "path": str(track_path),
                "mtime": 0.0,
                "size": 0,
                "remote_cover_url": "https://example.test/cover.jpg",
                "remote_cover_source_label": "Apple Music",
            }
        }
    }
    monkeypatch.setattr(
        library_indexing,
        "read_metadata_for_file",
        lambda path: {
            "path": str(path),
            "album": "Album",
            "artist": "Artist",
            "mtime": path.stat().st_mtime,
            "size": path.stat().st_size,
            "cover_path": None,
        },
    )
    monkeypatch.setattr(
        library_indexing,
        "apply_exception_override",
        lambda entry, overrides: entry.update({"exception_type": overrides.get(entry["path"])}),
    )

    updated_file_cache, _ = library_indexing.scan_library_file_cache(
        library_state,
        roots=[tmp_path],
        supported_extensions={".mp3"},
        image_extensions={".jpg"},
        exception_overrides={str(track_path): "Non-album rarity"},
    )

    assert updated_file_cache[str(track_path)]["remote_cover_url"] == "https://example.test/cover.jpg"
    assert updated_file_cache[str(track_path)]["remote_cover_source_label"] == "Apple Music"
    assert updated_file_cache[str(track_path)]["cover_path"] == str(cover_path)
    assert updated_file_cache[str(track_path)]["exception_type"] == "Non-album rarity"


@pytest.mark.parametrize("explicit", [False, True])
def test_full_metadata_reread_preserves_selection_authority_for_guarded_album_repair(tmp_path, monkeypatch, explicit):
    import hashlib
    from music_app.services.covers import Image
    from music_app.services.library import build_albums_from_file_cache

    album_root = tmp_path / "Album"
    random_root = tmp_path / "Random songs"
    album_root.mkdir()
    random_root.mkdir()
    paths = [album_root / "1.mp3", album_root / "2.mp3", random_root / "1.mp3"]
    for path in paths:
        path.write_bytes(b"track")
    proper_cover = album_root / "cover.png"
    wrong_cover = random_root / "cover.png"
    Image.new("RGB", (1600, 1600), "red").save(proper_cover)
    Image.new("RGB", (200, 200), "blue").save(wrong_cover)
    selected = wrong_cover
    if explicit:
        selected = album_root / "manual-choice.png"
        Image.new("RGB", (4000, 4000), "green").save(selected)
    revision = hashlib.sha256(selected.read_bytes()).hexdigest()
    def metadata(path):
        return {
            "path": str(path), "mtime": path.stat().st_mtime, "size": path.stat().st_size,
            "album": "Album", "album_artist": "Artist", "artist": "Artist",
            "title": f"Song {path.stem}", "track_number": int(path.stem),
            "disc_number": 1, "year": 2000, "duration_seconds": 180,
            "cover_path": None,
        }
    cache = {str(path): {**metadata(path), "cover_path": str(selected), "cover_revision": revision,
                        "cover_selection_origin": "user", "cover_selection_provenance": "explicit" if explicit else None,
                        "local_cover_width": 4000 if explicit else 200, "local_cover_height": 4000 if explicit else 200}
             for path in paths}
    monkeypatch.setattr(library_indexing, "read_metadata_for_file", metadata)
    updated, _ = library_indexing.scan_library_file_cache(
        {"file_cache": cache}, roots=[tmp_path], supported_extensions={".mp3"},
        image_extensions={".png"}, exception_overrides={}, use_existing_cache=False,
    )
    assert updated[str(paths[0])]["cover_path"] == str(selected)
    assert updated[str(paths[0])]["cover_revision"] == revision
    assert updated[str(paths[0])]["cover_selection_origin"] == "user"
    albums = build_albums_from_file_cache(updated)
    assert len(albums) == 1
    album = albums[0]
    assert len(album.tracks) == 2
    if explicit:
        assert album.cover_path == selected
        assert album.cover_selection_origin == "user"
        assert album.cover_selection_provenance == "explicit"
        assert (album.local_cover_width, album.local_cover_height) == (4000, 4000)
        assert not getattr(album, "cover_selection_repair_previous", None)
    else:
        assert album.cover_path == proper_cover
        assert album.cover_selection_origin == "automatic"
        assert album.cover_selection_repair_previous == {
            "cover_path": str(wrong_cover), "cover_revision": revision, "cover_selection_origin": "user",
        }


def test_scan_library_file_cache_repairs_missing_cover_paths(tmp_path: Path, monkeypatch):
    album_root = tmp_path / "Artist" / "Album"
    album_root.mkdir(parents=True)
    track_path = album_root / "song.mp3"
    cover_path = album_root / "cover.jpg"
    track_path.write_bytes(b"track")
    cover_path.write_bytes(b"cover")

    monkeypatch.setattr(
        library_indexing,
        "read_metadata_for_file",
        lambda path: {
            "path": str(path),
            "title": path.stem,
            "album": "Album",
            "artist": "Artist",
            "album_artist": "Artist",
            "track_number": None,
            "disc_number": None,
            "disc_number_raw": None,
            "year": 2000,
            "release_date": "2000-01-01",
            "edition": "",
            "album_rating": 0,
            "duration_seconds": 180,
            "mtime": path.stat().st_mtime,
            "size": path.stat().st_size,
            "cover_path": str(album_root / "missing.jpg"),
        },
    )

    updated_file_cache, _ = library_indexing.scan_library_file_cache(
        {"file_cache": {}},
        roots=[tmp_path],
        supported_extensions={".mp3"},
        image_extensions={".jpg"},
        exception_overrides={},
    )

    assert updated_file_cache[str(track_path)]["cover_path"] == str(cover_path)


def test_scan_library_file_cache_reuses_folder_cover_lookup_for_multiple_tracks(tmp_path: Path, monkeypatch):
    album_root = tmp_path / "Artist" / "Album"
    album_root.mkdir(parents=True)
    first_track = album_root / "song1.mp3"
    second_track = album_root / "song2.mp3"
    cover_path = album_root / "cover.jpg"
    first_track.write_bytes(b"track-1")
    second_track.write_bytes(b"track-2")
    cover_path.write_bytes(b"cover")

    cover_lookup_calls = []
    image_dimension_calls = []

    monkeypatch.setattr(
        library_indexing,
        "read_metadata_for_file",
        lambda path: {
            "path": str(path),
            "title": path.stem,
            "album": "Album",
            "artist": "Artist",
            "album_artist": "Artist",
            "track_number": None,
            "disc_number": None,
            "disc_number_raw": None,
            "year": 2000,
            "release_date": "2000-01-01",
            "edition": "",
            "album_rating": 0,
            "duration_seconds": 180,
            "mtime": path.stat().st_mtime,
            "size": path.stat().st_size,
            "cover_path": None,
        },
    )
    monkeypatch.setattr(
        library_indexing,
        "find_cover_for_track_folder",
        lambda folder, image_extensions: cover_lookup_calls.append((str(folder), tuple(sorted(image_extensions)))) or cover_path,
    )
    monkeypatch.setattr(
        library_indexing,
        "image_dimensions",
        lambda path, **_kwargs: image_dimension_calls.append(str(path)) or (1200, 1200),
    )

    updated_file_cache, _ = library_indexing.scan_library_file_cache(
        {"file_cache": {}},
        roots=[tmp_path],
        supported_extensions={".mp3"},
        image_extensions={".jpg"},
        exception_overrides={},
    )

    assert len(updated_file_cache) == 2
    assert cover_lookup_calls == [(str(album_root), (".jpg",))]
    assert image_dimension_calls == [str(cover_path)]
    assert updated_file_cache[str(first_track)]["local_cover_width"] == 1200
    assert updated_file_cache[str(second_track)]["local_cover_height"] == 1200


def test_full_scan_derives_cover_revision_from_same_path_cover_bytes(tmp_path: Path, monkeypatch):
    album_root = tmp_path / "Artist" / "Album"
    album_root.mkdir(parents=True)
    first_track = album_root / "song1.mp3"
    second_track = album_root / "song2.mp3"
    cover_path = album_root / "cover.jpg"
    first_track.write_bytes(b"track-1")
    second_track.write_bytes(b"track-2")
    original_cover_bytes = b"original-cover-bytes"
    replacement_cover_bytes = b"replacement-cover-bytes"
    cover_path.write_bytes(original_cover_bytes)

    monkeypatch.setattr(
        library_indexing,
        "read_metadata_for_file",
        lambda path: {
            "path": str(path),
            "title": path.stem,
            "album": "Album",
            "artist": "Artist",
            "album_artist": "Artist",
            "mtime": path.stat().st_mtime,
            "size": path.stat().st_size,
            "cover_path": None,
        },
    )
    monkeypatch.setattr(library_indexing, "image_dimensions", lambda _path, **_kwargs: (1200, 1200))
    revision_calls = []
    real_cover_revision_for_path = library_indexing.cover_revision_for_path
    monkeypatch.setattr(
        library_indexing,
        "cover_revision_for_path",
        lambda path: revision_calls.append(path) or real_cover_revision_for_path(path),
    )

    library_state = {"file_cache": {}}
    first_cache, _ = library_indexing.scan_library_file_cache(
        library_state,
        roots=[tmp_path],
        supported_extensions={".mp3"},
        image_extensions={".jpg"},
        exception_overrides={},
        use_existing_cache=False,
    )
    original_revision = hashlib.sha256(original_cover_bytes).hexdigest()

    assert {entry["cover_revision"] for entry in first_cache.values()} == {
        original_revision
    }
    assert revision_calls == [cover_path]

    cover_path.write_bytes(replacement_cover_bytes)
    revision_calls.clear()
    library_state["file_cache"] = first_cache
    second_cache, _ = library_indexing.scan_library_file_cache(
        library_state,
        roots=[tmp_path],
        supported_extensions={".mp3"},
        image_extensions={".jpg"},
        exception_overrides={},
    )
    replacement_revision = hashlib.sha256(replacement_cover_bytes).hexdigest()

    assert replacement_revision != original_revision
    assert {entry["cover_path"] for entry in second_cache.values()} == {str(cover_path)}
    assert {entry["cover_revision"] for entry in second_cache.values()} == {
        replacement_revision
    }
    assert revision_calls == [cover_path]


def test_scan_library_file_cache_reuses_existing_cover_validation_for_multiple_cached_tracks(tmp_path: Path, monkeypatch):
    album_root = tmp_path / "Artist" / "Album"
    album_root.mkdir(parents=True)
    first_track = album_root / "song1.mp3"
    second_track = album_root / "song2.mp3"
    cover_path = album_root / "cover.jpg"
    first_track.write_bytes(b"track-1")
    second_track.write_bytes(b"track-2")
    cover_path.write_bytes(b"cover")

    first_stat = first_track.stat()
    second_stat = second_track.stat()
    existing_entry = lambda path, stat: {
        "path": str(path),
        "title": path.stem,
        "album": "Album",
        "artist": "Artist",
        "album_artist": "Artist",
        "track_number": None,
        "disc_number": None,
        "disc_number_raw": None,
        "year": 2000,
        "release_date": "2000-01-01",
        "embedded_cue": None,
        "codec": None, "bitrate": None, "sample_rate": None, "bit_depth": None,
        "edition": "",
        "album_rating": 0,
        "duration_seconds": 180,
        "mtime": stat.st_mtime,
        "size": stat.st_size,
        "cover_path": str(cover_path),
        "compilation_tag": None,
        "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION,
    }

    find_cover_calls = []
    image_dimension_calls = []

    monkeypatch.setattr(
        library_indexing,
        "find_cover_for_track_folder",
        lambda folder, image_extensions: find_cover_calls.append(str(folder)) or cover_path,
    )
    monkeypatch.setattr(
        library_indexing,
        "image_dimensions",
        lambda path, **_kwargs: image_dimension_calls.append(str(path)) or (1400, 1400),
    )

    updated_file_cache, _ = library_indexing.scan_library_file_cache(
        {
            "file_cache": {
                str(first_track): existing_entry(first_track, first_stat),
                str(second_track): existing_entry(second_track, second_stat),
            }
        },
        roots=[tmp_path],
        supported_extensions={".mp3"},
        image_extensions={".jpg"},
        exception_overrides={},
    )

    assert len(updated_file_cache) == 2
    assert find_cover_calls == []
    assert image_dimension_calls == [str(cover_path)]
    assert updated_file_cache[str(first_track)]["local_cover_width"] == 1400
    assert updated_file_cache[str(second_track)]["local_cover_height"] == 1400


def test_incremental_scan_reuses_unchanged_persisted_cover_validation(tmp_path: Path, monkeypatch):
    album_root = tmp_path / "Artist" / "Album"
    album_root.mkdir(parents=True)
    track_path = album_root / "song.mp3"
    cover_path = album_root / "cover.jpg"
    track_path.write_bytes(b"track")
    cover_path.write_bytes(b"cover")
    track_stat = track_path.stat()
    cover_stat = cover_path.stat()
    existing_entry = {
        "path": str(track_path),
        "title": "Song",
        "album": "Album",
        "artist": "Artist",
        "album_artist": "Artist",
        "track_number": 1,
        "disc_number": None,
        "disc_number_raw": None,
        "year": 2000,
        "release_date": "2000-01-01",
        "embedded_cue": None,
        "codec": None, "bitrate": None, "sample_rate": None, "bit_depth": None,
        "edition": "",
        "album_rating": 0,
        "duration_seconds": 180,
        "mtime": track_stat.st_mtime,
        "size": track_stat.st_size,
        "cover_path": str(cover_path),
        "cover_revision": "cached-cover-revision",
        "local_cover_width": 1400,
        "local_cover_height": 1400,
        "cover_validation_path": str(cover_path),
        "cover_validation_mtime_ns": cover_stat.st_mtime_ns,
        "cover_validation_size": cover_stat.st_size,
        "compilation_tag": None,
        "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION,
    }

    monkeypatch.setattr(
        library_indexing,
        "image_dimensions",
        lambda *_args, **_kwargs: pytest.fail("unchanged cover must not be decoded"),
    )
    monkeypatch.setattr(
        library_indexing,
        "cover_revision_for_path",
        lambda *_args, **_kwargs: pytest.fail("unchanged cover must not be rehashed"),
    )

    updated_file_cache, _ = library_indexing.scan_library_file_cache(
        {"file_cache": {str(track_path): existing_entry}},
        roots=[tmp_path],
        supported_extensions={".mp3"},
        image_extensions={".jpg"},
        exception_overrides={},
    )

    updated_entry = updated_file_cache[str(track_path)]
    assert updated_entry["cover_revision"] == "cached-cover-revision"
    assert updated_entry["local_cover_width"] == 1400
    assert updated_entry["local_cover_height"] == 1400
    assert updated_entry["cover_validation_path"] == str(cover_path)
    assert updated_entry["cover_validation_mtime_ns"] == cover_stat.st_mtime_ns
    assert updated_entry["cover_validation_size"] == cover_stat.st_size


def test_scan_stage_elapsed_seconds_freezes_completed_stages():
    library_state = {}

    library_indexing.reset_scan_stage_timings(library_state)
    library_indexing.start_scan_stage(library_state, "discover", now=10.0)

    assert library_indexing.resolve_scan_stage_elapsed_seconds(
        library_state, now=12.5,
    ) == {"discover": 2.5}

    library_indexing.finish_scan_stage(library_state, "discover", now=14.0)
    assert library_indexing.resolve_scan_stage_elapsed_seconds(
        library_state, now=99.0,
    ) == {"discover": 4.0}


def test_scan_library_file_cache_tracks_eta_and_album_folder_progress(tmp_path: Path, monkeypatch):
    first_album = tmp_path / "Artist" / "Album"
    second_album = tmp_path / "Artist" / "Other Album" / "Disc 1"
    first_album.mkdir(parents=True)
    second_album.mkdir(parents=True)
    first_track = first_album / "song1.mp3"
    second_track = second_album / "song2.mp3"
    first_track.write_bytes(b"track-1")
    second_track.write_bytes(b"track-2")

    time_values = iter([100.0, 101.0, 102.0, 104.0])
    monkeypatch.setattr(library_indexing.time, "time", lambda: next(time_values))
    monkeypatch.setattr(
        library_indexing,
        "read_metadata_for_file",
        lambda path: {
            "path": str(path),
            "title": path.stem,
            "album": path.parent.name,
            "artist": "Artist",
            "album_artist": "Artist",
            "track_number": None,
            "disc_number": None,
            "disc_number_raw": None,
            "year": 2000,
            "release_date": "2000-01-01",
            "embedded_cue": None,
            "edition": "",
            "album_rating": 0,
            "duration_seconds": 180,
            "mtime": path.stat().st_mtime,
            "size": path.stat().st_size,
            "cover_path": None,
        },
    )

    library_state = {"file_cache": {}}
    updated_file_cache, last_scan = library_indexing.scan_library_file_cache(
        library_state,
        roots=[tmp_path],
        supported_extensions={".mp3"},
        image_extensions={".jpg"},
        exception_overrides={},
    )

    assert len(updated_file_cache) == 2
    assert last_scan == 104.0
    assert library_state["scan_total"] == 2
    assert library_state["scan_processed"] == 2
    assert library_state["scan_elapsed_seconds"] == 4.0
    assert library_state["scan_estimated_remaining_seconds"] == 0.0
    assert library_state["scan_files_per_second"] == 1.0
    assert library_state["scan_album_folders_processed"] == 2
    assert library_state["scan_album_folders_total"] == 2


def test_scan_library_file_cache_publishes_partial_albums_during_scan(tmp_path: Path, monkeypatch):
    artist_root = tmp_path / "Artist"
    first_album = artist_root / "Album One"
    second_album = artist_root / "Album Two"
    first_album.mkdir(parents=True)
    second_album.mkdir(parents=True)

    for index in range(250):
        (first_album / f"track-{index:03d}.mp3").write_bytes(b"track")
    (second_album / "track-251.mp3").write_bytes(b"track")

    published_counts = []
    partial_snapshots = []
    original_build = library_indexing.build_albums_from_file_cache

    def counting_build(file_cache, separate_release_keys=None):
        albums = original_build(file_cache, separate_release_keys)
        published_counts.append(len(albums))
        return albums

    monkeypatch.setattr(library_indexing, "build_albums_from_file_cache", counting_build)
    monkeypatch.setattr(
        library_indexing,
        "read_metadata_for_file",
        lambda path: {
            "path": str(path),
            "album": path.parent.name,
            "artist": "Artist",
            "album_artist": "Artist",
            "title": path.stem,
            "track_number": None,
            "disc_number": None,
            "disc_number_raw": None,
            "year": 2000,
            "release_date": "2000-01-01",
            "edition": "",
            "album_rating": 0,
            "duration_seconds": 180,
            "mtime": path.stat().st_mtime,
            "size": path.stat().st_size,
            "cover_path": None,
        },
    )

    library_state = {"file_cache": {}, "albums": [], "separate_release_keys": set()}
    publication_state = {"file_cache": {}, "albums": [], "separate_release_keys": set()}
    updated_file_cache, _ = library_indexing.scan_library_file_cache(
        library_state,
        roots=[tmp_path],
        supported_extensions={".mp3"},
        image_extensions={".jpg"},
        exception_overrides={},
        publication_state=publication_state,
        publish_partial_snapshot=lambda: partial_snapshots.append(
            (
                len(publication_state["file_cache"]),
                len(publication_state["albums"]),
            )
        ),
    )

    assert len(updated_file_cache) == 251
    assert published_counts
    assert published_counts[0] == 1
    assert published_counts[-1] == 2
    assert partial_snapshots == [(250, 1)]
    assert len(publication_state["albums"]) == 2


def test_cache_aware_incremental_scan_skips_unchanged_partial_album_publication(
    tmp_path: Path,
    monkeypatch,
):
    album_root = tmp_path / "Artist" / "Album"
    album_root.mkdir(parents=True)

    existing_paths = []
    for index in range(250):
        path = album_root / f"track-{index:03d}.mp3"
        path.write_bytes(b"track")
        existing_paths.append(path)
    new_path = album_root / "track-250.mp3"
    new_path.write_bytes(b"new-track")

    def metadata_for(path: Path) -> dict[str, object]:
        stat = path.stat()
        return {
            "path": str(path),
            "album": "Album",
            "artist": "Artist",
            "album_artist": "Artist",
            "title": path.stem,
            "track_number": None,
            "disc_number": None,
            "disc_number_raw": None,
            "year": 2000,
            "release_date": "2000-01-01",
            "embedded_cue": None,
            "codec": None, "bitrate": None, "sample_rate": None, "bit_depth": None,
            "edition": "",
            "album_rating": 0,
            "duration_seconds": 180,
            "mtime": stat.st_mtime,
            "size": stat.st_size,
            "cover_path": None,
            "compilation_tag": None,
            "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION,
        }

    existing_cache = {
        str(path): metadata_for(path)
        for path in existing_paths
    }
    publication_state = {
        "file_cache": existing_cache,
        "albums": library_indexing.build_albums_from_file_cache(existing_cache),
        "separate_release_keys": set(),
    }
    library_state = {
        "file_cache": existing_cache,
        "albums": publication_state["albums"],
        "separate_release_keys": set(),
    }
    published_input_sizes = []
    partial_snapshots = []
    original_build = library_indexing.build_albums_from_file_cache

    def counting_build(file_cache, separate_release_keys=None):
        published_input_sizes.append(len(file_cache))
        return original_build(file_cache, separate_release_keys)

    def read_new_metadata(path: Path):
        assert path == new_path
        return metadata_for(path)

    monkeypatch.setattr(library_indexing, "build_albums_from_file_cache", counting_build)
    monkeypatch.setattr(library_indexing, "read_metadata_for_file", read_new_metadata)

    updated_file_cache, _ = library_indexing.scan_library_file_cache(
        library_state,
        roots=[tmp_path],
        supported_extensions={".mp3"},
        image_extensions={".jpg"},
        exception_overrides={},
        use_existing_cache=True,
        publication_state=publication_state,
        publish_partial_snapshot=lambda: partial_snapshots.append(
            len(publication_state["file_cache"])
        ),
    )

    assert len(updated_file_cache) == 251
    assert published_input_sizes == [251]
    assert partial_snapshots == []
    assert len(publication_state["file_cache"]) == 251
    assert len(publication_state["albums"]) == 1
    assert len(publication_state["albums"][0].tracks) == 251


def test_scan_library_file_cache_stages_publication_while_live_progress_remains_visible(
    tmp_path: Path,
    monkeypatch,
):
    album_root = tmp_path / "New Artist" / "New Album"
    album_root.mkdir(parents=True)
    track_path = album_root / "new-song.mp3"
    track_path.write_bytes(b"track")

    old_file_cache = {
        "old-song.mp3": {
            "path": "old-song.mp3",
            "album": "Old Album",
            "artist": "Old Artist",
            "album_artist": "Old Artist",
            "title": "Old Song",
        }
    }
    old_album = SimpleNamespace(key="old artist::old album", name="Old Album")
    library_state = {
        "file_cache": old_file_cache,
        "albums": [old_album],
        "separate_release_keys": {"old artist::old album"},
        "scan_generation": 3,
        "scan_in_progress": True,
    }
    publication_state = {
        "file_cache": old_file_cache,
        "albums": [old_album],
        "separate_release_keys": {"new artist::new album"},
    }
    monkeypatch.setattr(
        library_indexing,
        "read_metadata_for_file",
        lambda path: {
            "path": str(path),
            "album": "New Album",
            "artist": "New Artist",
            "album_artist": "New Artist",
            "title": "New Song",
            "track_number": 1,
            "disc_number": 1,
            "year": 2026,
            "mtime": path.stat().st_mtime,
            "size": path.stat().st_size,
            "cover_path": None,
        },
    )

    assert "publication_state" in inspect.signature(
        library_indexing.scan_library_file_cache
    ).parameters
    updated_file_cache, _ = library_indexing.scan_library_file_cache(
        library_state,
        roots=[tmp_path],
        supported_extensions={".mp3"},
        image_extensions={".jpg"},
        exception_overrides={},
        use_existing_cache=False,
        expected_scan_generation=3,
        publication_state=publication_state,
    )

    assert set(updated_file_cache) == {str(track_path)}
    assert library_state["file_cache"] is old_file_cache
    assert library_state["albums"] == [old_album]
    assert library_state["separate_release_keys"] == {"old artist::old album"}
    assert library_state["scan_total"] == 1
    assert library_state["scan_processed"] == 1
    assert library_state["scan_current_path"] == ""
    assert set(publication_state["file_cache"]) == {str(track_path)}
    assert len(publication_state["albums"]) == 1
    assert publication_state["albums"][0].name == "New Album"


def test_scan_library_file_cache_recovers_unchanged_v2_unknown_album_metadata(
    tmp_path: Path,
    monkeypatch,
):
    album_root = tmp_path / "Artist" / "Album"
    album_root.mkdir(parents=True)
    legacy_track = album_root / "legacy.mp3"
    complete_track = album_root / "complete.mp3"
    legacy_track.write_bytes(b"legacy")
    complete_track.write_bytes(b"complete")

    def cached_entry(path: Path, *, rating: int | None, complete: bool):
        stat = path.stat()
        entry = {
            "path": str(path),
            "title": path.stem,
            "album": "Album",
            "artist": "Artist",
            "album_artist": "Artist",
            "album_rating": rating,
            "mtime": stat.st_mtime,
            "size": stat.st_size,
            "cover_path": None,
        }
        if complete:
            entry["metadata_schema_version"] = FILE_METADATA_SCHEMA_VERSION
            entry["compilation_tag"] = None
            entry["release_date"] = None
            entry["embedded_cue"] = None
            entry.update(codec=None, bitrate=None, sample_rate=None, bit_depth=None)
        return entry

    legacy_entry = cached_entry(legacy_track, rating=None, complete=True)
    legacy_entry["metadata_schema_version"] = 2
    legacy_entry.update({
        "album": "",
        "artist": "Unknown Artist",
        "album_artist": "Unknown Artist",
    })
    complete_entry = cached_entry(complete_track, rating=7, complete=True)
    metadata_calls: list[Path] = []

    def read_metadata(path: Path):
        metadata_calls.append(path)
        entry = cached_entry(path, rating=9, complete=True)
        if path == legacy_track:
            entry.update({
                "album": "L.I.F.T.",
                "artist": "The Neal Morse Band",
                "album_artist": "The Neal Morse Band",
            })
        return entry

    monkeypatch.setattr(library_indexing, "read_metadata_for_file", read_metadata)
    monkeypatch.setattr(
        library_indexing,
        "find_cover_for_track_folder",
        lambda *_args, **_kwargs: None,
    )

    updated_file_cache, _ = library_indexing.scan_library_file_cache(
        {
            "file_cache": {
                str(legacy_track): legacy_entry,
                str(complete_track): complete_entry,
            }
        },
        roots=[tmp_path],
        supported_extensions={".mp3"},
        image_extensions={".jpg"},
        exception_overrides={},
    )

    assert metadata_calls == [legacy_track]
    assert updated_file_cache[str(legacy_track)]["album_rating"] == 9
    assert updated_file_cache[str(legacy_track)]["album"] == "L.I.F.T."
    assert {
        (album.album_artist, album.name)
        for album in library_indexing.build_albums_from_file_cache(updated_file_cache)
    } == {
        ("Artist", "Album"),
        ("The Neal Morse Band", "L.I.F.T."),
    }
    assert (
        updated_file_cache[str(legacy_track)]["metadata_schema_version"]
        == FILE_METADATA_SCHEMA_VERSION
    )
    assert updated_file_cache[str(complete_track)]["album_rating"] == 7


def test_force_scan_preserves_persisted_album_compilation_classification(
    tmp_path: Path,
    monkeypatch,
):
    album_root = tmp_path / "Control Family" / "Non-Compilation Cross-Credits"
    album_root.mkdir(parents=True)
    track_path = album_root / "01.mp3"
    track_path.write_bytes(b"changed-track")
    previous_entry = {
        "path": str(track_path),
        "title": "Control Signal",
        "album": "Non-Compilation Cross-Credits",
        "artist": "Control Signal Partner",
        "album_artist": "Control Signal Lead",
        "track_number": 1,
        "disc_number": 1,
        "disc_number_raw": "1",
        "year": 2026,
        "release_date": "2026-01-01",
        "edition": "",
        "album_rating": None,
        "duration_seconds": 180,
        "mtime": 0.0,
        "size": 0,
        "cover_path": None,
        "is_compilation": False,
        "compilation_tag": None,
        "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION,
    }
    monkeypatch.setattr(
        library_indexing,
        "read_metadata_for_file",
        lambda path: {
            **previous_entry,
            "path": str(path),
            "mtime": path.stat().st_mtime,
            "size": path.stat().st_size,
        }
        | {"is_compilation": True},
    )
    monkeypatch.setattr(
        library_indexing,
        "find_cover_for_track_folder",
        lambda *_args, **_kwargs: None,
    )

    updated_file_cache, _ = library_indexing.scan_library_file_cache(
        {"file_cache": {str(track_path): previous_entry}},
        roots=[tmp_path],
        supported_extensions={".mp3"},
        image_extensions={".jpg"},
        exception_overrides={},
        use_existing_cache=False,
    )

    assert updated_file_cache[str(track_path)]["is_compilation"] is False


def test_a_full_scan_reading_a_file_again_keeps_the_album_the_app_filled(tmp_path, monkeypatch):
    path = tmp_path / "songs" / "Harbour Glass.mp3"
    path.parent.mkdir()
    path.write_bytes(b"changed")
    tags = {"path": str(path), "title": "Harbour Glass", "album": "Salt Roads", "artist": "Copper Tide",
            "album_artist": "Copper Tide", "track_number": 3, "disc_number": 1, "duration_seconds": 200, "mtime": 0.0,
            "size": 0, "cover_path": None, "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION}
    monkeypatch.setattr(library_indexing, "read_metadata_for_file", lambda read: {
        **tags, "mtime": read.stat().st_mtime, "size": read.stat().st_size})
    monkeypatch.setattr(library_indexing, "find_cover_for_track_folder", lambda *_args, **_kwargs: None)

    entries, _ = library_indexing.scan_library_file_cache(
        {"file_cache": {str(path): {**tags, "kept_loose_album": "Salt Roads"}}}, roots=[tmp_path],
        supported_extensions={".mp3"}, image_extensions={".jpg"}, exception_overrides={}, use_existing_cache=False)

    assert library_indexing.build_albums_from_file_cache(entries) == []


def test_cached_album_classification_cannot_mask_unread_physical_compilation_tag(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from mutagen.id3 import TCMP
    from music_app.services import metadata
    from music_app.services.library import build_albums_from_file_cache

    folder = tmp_path / "Rain Man"
    folder.mkdir()
    previous = {}
    tags_by_path = {}
    for number, artist in enumerate(["Belle Stars", "Watcher Compilation Performer"], start=1):
        path = folder / f"{number}.mp3"
        path.write_bytes(b"synthetic soundtrack")
        stat = path.stat()
        previous[str(path)] = {
            "path": str(path), "mtime": stat.st_mtime, "size": stat.st_size,
            "album": "Rain Man", "album_artist": "Various Artists", "artist": artist,
            "title": f"Track {number}", "track_number": number, "year": 1988,
            "release_date": None, "is_compilation": False,
            "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION,
        }
        tags_by_path[str(path)] = {
            "TALB": ["Rain Man"], "TPE2": ["Various Artists"], "TPE1": [artist],
            "TIT2": [f"Track {number}"], "TRCK": [str(number)], "TDRC": ["1988"],
            "TCMP": TCMP(encoding=3, text=["1"]),
        }
    # read_tags hands mutagen its one open file, never the path: the fake finds the tags by the file's name.
    monkeypatch.setattr(metadata, "MutagenFile",
                        lambda source: SimpleNamespace(tags=tags_by_path[str(getattr(source, "name", source))]))
    reads = []
    def read_metadata(path):
        reads.append(str(path))
        return metadata.read_metadata_for_file(path)
    monkeypatch.setattr(library_indexing, "read_metadata_for_file", read_metadata)
    monkeypatch.setattr(library_indexing, "find_cover_for_track_folder", lambda *_args, **_kwargs: None)

    updated, _ = library_indexing.scan_library_file_cache(
        {"file_cache": previous}, roots=[tmp_path], supported_extensions={".mp3"},
        image_extensions={".jpg"}, exception_overrides={}, use_existing_cache=True,
    )
    assert sorted(reads) == sorted(previous)
    assert all(entry["compilation_tag"] is True for entry in updated.values())
    albums = build_albums_from_file_cache(updated)
    assert len(albums) == 1
    assert albums[0].album_artist == "Various Artists"
    assert albums[0].is_compilation is True


def test_partial_scan_publish_schedule_keeps_first_browse_and_bounds_rebuilds():
    checkpoints = [
        processed
        for processed in range(1, 3001)
        if library_indexing._should_publish_partial_scan(processed=processed, total=3000)
    ]

    assert checkpoints == [250, 1250, 2250]
    assert not library_indexing._should_publish_partial_scan(processed=249, total=3000)
    assert not library_indexing._should_publish_partial_scan(processed=3000, total=3000)
    assert not library_indexing._should_publish_partial_scan(processed=200, total=200)


def test_large_album_projection_has_exact_yield_cadence_without_changing_output_order(monkeypatch):
    file_cache = {}
    for index in range(3000):
        artist_number = index // 30
        album_number = index // 3
        path = f"C:/Music/Artist {artist_number:03d}/Album {album_number:04d}/track-{index:04d}.mp3"
        file_cache[path] = {
            "path": path,
            "album": f"Album {album_number:04d}",
            "artist": f"Artist {artist_number:03d}",
            "album_artist": f"Artist {artist_number:03d}",
            "title": f"Track {index % 3 + 1}",
            "track_number": index % 3 + 1,
            "disc_number": 1,
            "year": 2000 + album_number % 20,
            "duration_seconds": 180,
            "cover_path": None,
        }

    pauses = []
    monkeypatch.setattr(library.foreground_requests, "pause", lambda *_limit: pauses.append(1) or 0.0)
    albums = library.build_albums_from_file_cache(file_cache)

    # Every 100 files or 10 albums of each whole-build pass, the grouping, bucket, classification and duplicate
    # passes too: a gallery read waited seconds behind an 11 s pass without a pause.
    assert len(pauses) == 715
    assert len(albums) == 1000
    assert [album.name for album in albums[:3]] == ["Album 0000", "Album 0001", "Album 0002"]
    assert [track.title for track in albums[0].tracks] == ["Track 1", "Track 2", "Track 3"]
    assert [album.name for album in albums[-3:]] == ["Album 0997", "Album 0998", "Album 0999"]


def test_album_projection_yields_zero_times_below_large_build_threshold(monkeypatch):
    file_cache = {
        f"C:/Music/Artist/Album {index:04d}/track.mp3": {
            "path": f"C:/Music/Artist/Album {index:04d}/track.mp3",
            "album": f"Album {index:04d}",
            "artist": "Artist",
            "album_artist": "Artist",
            "title": "Track",
        }
        for index in range(999)
    }
    pauses = []
    monkeypatch.setattr(library.foreground_requests, "pause", lambda *_limit: pauses.append(1) or 0.0)

    albums = library.build_albums_from_file_cache(file_cache)

    assert len(albums) == 999
    assert pauses == []


def test_filtered_large_projection_still_yields_by_source_input_cadence(monkeypatch):
    file_cache = {}
    for index in range(3000):
        path = f"C:/Music/Artist/Loose/track-{index:04d}.mp3"
        file_cache[path] = {
            "path": path,
            "album": "Non Album" if index % 2 else "Filtered Album",
            "artist": "Artist",
            "album_artist": "Artist",
            "title": f"Track {index}",
            "exception_type": "non_album" if index % 2 == 0 else "",
        }
    pauses = []
    monkeypatch.setattr(library.foreground_requests, "pause", lambda *_limit: pauses.append(1) or 0.0)

    albums = library.build_albums_from_file_cache(file_cache)

    assert albums == []
    assert len(pauses) == 54


def test_scan_library_file_cache_bounds_projection_rebuilds_and_keeps_exact_final_state(
    tmp_path: Path,
    monkeypatch,
):
    discovered = []
    expected_paths = set()
    for index in range(3000):
        path = tmp_path / f"Artist {index // 30:03d}" / f"Album {index // 3:04d}" / f"track-{index:04d}.mp3"
        discovered.append((path, SimpleNamespace(st_mtime=1.0, st_size=5)))
        expected_paths.add(str(path))

    stale_path = tmp_path / "Stale Artist" / "Stale Album" / "stale.mp3"
    first_path = discovered[0][0]
    library_state = {
        "file_cache": {
            str(first_path): {
                "path": str(first_path),
                "album": "Old Album Name",
                "artist": "Artist 000",
                "album_artist": "Artist 000",
                "title": "old title",
                "mtime": 0.0,
                "size": 5,
                "cover_path": None,
                "remote_cover_url": "https://example.test/preserved.jpg",
            },
            str(stale_path): {
                "path": str(stale_path),
                "album": "Stale Album",
                "artist": "Stale Artist",
                "album_artist": "Stale Artist",
                "title": "stale",
                "mtime": 0.0,
                "size": 5,
                "cover_path": None,
            },
        },
        "albums": [],
        "separate_release_keys": set(),
    }

    monkeypatch.setattr(
        library_indexing,
        "_discover_music_files_with_stats",
        lambda *_args, **_kwargs: (discovered, 1000, 15_000),
    )
    monkeypatch.setattr(library_indexing, "find_cover_for_track_folder", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        library_indexing,
        "read_metadata_for_file",
        lambda path: {
            "path": str(path),
            "album": path.parent.name,
            "artist": path.parent.parent.name,
            "album_artist": path.parent.parent.name,
            "title": path.stem,
            "track_number": None,
            "disc_number": None,
            "disc_number_raw": None,
            "year": 2000,
            "release_date": "2000-01-01",
            "edition": "",
            "album_rating": 0,
            "duration_seconds": 180,
            "mtime": 1.0,
            "size": 5,
            "cover_path": None,
        },
    )

    publish_counts = []
    published_album_names = []
    published_first_entries = []
    original_publish = library_indexing._publish_partial_scan_albums

    def recording_publish(state, updated_file_cache, **kwargs):
        original_publish(state, updated_file_cache, **kwargs)
        publish_counts.append(len(updated_file_cache))
        published_album_names.append({str(getattr(album, "name", "") or "") for album in state["albums"]})
        published_first_entries.append(dict(state["file_cache"][str(first_path)]))

    monkeypatch.setattr(library_indexing, "_publish_partial_scan_albums", recording_publish)

    updated_file_cache, _ = library_indexing.scan_library_file_cache(
        library_state,
        roots=[tmp_path],
        supported_extensions={".mp3"},
        image_extensions={".jpg"},
        exception_overrides={},
    )

    assert publish_counts == [250, 1250, 2250, 3000]
    assert "Album 0000" in published_album_names[0]
    assert "Old Album Name" not in published_album_names[0]
    assert "Stale Album" in published_album_names[0]
    assert published_first_entries[0]["album"] == "Album 0000"
    assert published_first_entries[0]["remote_cover_url"] == "https://example.test/preserved.jpg"
    assert set(updated_file_cache) == expected_paths
    assert set(library_state["file_cache"]) == expected_paths
    assert len(library_state["albums"]) == 1000
    assert "Stale Album" not in published_album_names[-1]
    assert updated_file_cache[str(first_path)]["remote_cover_url"] == "https://example.test/preserved.jpg"


def test_forced_full_rescan_with_existing_projection_builds_only_final_album_state(
    tmp_path: Path,
    monkeypatch,
):
    discovered = [
        (
            tmp_path
            / f"Artist {index // 100:03d}"
            / f"Album {index // 10:04d}"
            / f"track-{index:04d}.mp3",
            SimpleNamespace(st_mtime=1.0, st_size=5),
        )
        for index in range(7_201)
    ]
    existing_path = str(discovered[0][0])
    existing_entry = {
        "path": existing_path,
        "album": "Previously Indexed",
        "artist": "Existing Artist",
        "album_artist": "Existing Artist",
        "title": "Existing Track",
        "mtime": 0.0,
        "size": 5,
        "cover_path": None,
    }
    existing_albums = [SimpleNamespace(name="Previously Indexed")]
    library_state = {
        "file_cache": {existing_path: existing_entry},
        "albums": existing_albums,
        "separate_release_keys": set(),
    }
    publication_state = {
        "file_cache": {existing_path: existing_entry},
        "albums": existing_albums,
        "separate_release_keys": set(),
    }
    projection_input_sizes = []
    partial_snapshots = []

    monkeypatch.setattr(
        library_indexing,
        "_discover_music_files_with_stats",
        lambda *_args, **_kwargs: (discovered, 721, 36_005),
    )
    monkeypatch.setattr(
        library_indexing,
        "read_metadata_for_file",
        lambda path: {
            "path": str(path),
            "album": path.parent.name,
            "artist": path.parent.parent.name,
            "album_artist": path.parent.parent.name,
            "title": path.stem,
            "mtime": 1.0,
            "size": 5,
            "cover_path": None,
        },
    )
    monkeypatch.setattr(
        library_indexing,
        "find_cover_for_track_folder",
        lambda *_args, **_kwargs: None,
    )

    def recording_build(file_cache, _separate_release_keys=None):
        projection_input_sizes.append(len(file_cache))
        return [SimpleNamespace(name="Final Projection")]

    monkeypatch.setattr(
        library_indexing,
        "build_albums_from_file_cache",
        recording_build,
    )

    updated_file_cache, _ = library_indexing.scan_library_file_cache(
        library_state,
        roots=[tmp_path],
        supported_extensions={".mp3"},
        image_extensions={".jpg"},
        exception_overrides={},
        use_existing_cache=False,
        publication_state=publication_state,
        publish_partial_snapshot=lambda: partial_snapshots.append(
            len(publication_state["file_cache"])
        ),
    )

    assert projection_input_sizes == [7_201]
    assert partial_snapshots == []
    assert len(updated_file_cache) == 7_201
    assert publication_state["file_cache"] == updated_file_cache
    assert publication_state["albums"][0].name == "Final Projection"


def test_scan_library_file_cache_keeps_existing_library_visible_during_partial_publish(tmp_path: Path, monkeypatch):
    artist_root = tmp_path / "Artist"
    first_album = artist_root / "Album One"
    second_album = artist_root / "Album Two"
    first_album.mkdir(parents=True)
    second_album.mkdir(parents=True)

    for index in range(250):
        (first_album / f"track-{index:03d}.mp3").write_bytes(b"track")
    (second_album / "track-251.mp3").write_bytes(b"track")

    previous_track = artist_root / "Previously Indexed" / "track-000.mp3"
    previous_track.parent.mkdir(parents=True)
    previous_track.write_bytes(b"older-track")
    previous_track_mtime = previous_track.stat().st_mtime
    previous_track_size = previous_track.stat().st_size
    previous_track.unlink()

    published_album_names = []
    original_build = library_indexing.build_albums_from_file_cache

    def recording_build(file_cache, separate_release_keys=None):
        albums = original_build(file_cache, separate_release_keys)
        published_album_names.append(sorted(str(getattr(album, "name", "") or "") for album in albums))
        return albums

    monkeypatch.setattr(library_indexing, "build_albums_from_file_cache", recording_build)
    monkeypatch.setattr(
        library_indexing,
        "read_metadata_for_file",
        lambda path: {
            "path": str(path),
            "album": path.parent.name,
            "artist": "Artist",
            "album_artist": "Artist",
            "title": path.stem,
            "track_number": None,
            "disc_number": None,
            "disc_number_raw": None,
            "year": 2000,
            "release_date": "2000-01-01",
            "edition": "",
            "album_rating": 0,
            "duration_seconds": 180,
            "mtime": path.stat().st_mtime,
            "size": path.stat().st_size,
            "cover_path": None,
        },
    )

    library_state = {
        "file_cache": {
            str(previous_track): {
                "path": str(previous_track),
                "album": "Previously Indexed",
                "artist": "Artist",
                "album_artist": "Artist",
                "title": previous_track.stem,
                "track_number": None,
                "disc_number": None,
                "disc_number_raw": None,
                "year": 1999,
                "release_date": "1999-01-01",
                "edition": "",
                "album_rating": 0,
                "duration_seconds": 180,
                "mtime": previous_track_mtime,
                "size": previous_track_size,
                "cover_path": None,
            },
        },
        "albums": [],
        "separate_release_keys": set(),
    }
    updated_file_cache, _ = library_indexing.scan_library_file_cache(
        library_state,
        roots=[tmp_path],
        supported_extensions={".mp3"},
        image_extensions={".jpg"},
        exception_overrides={},
        use_existing_cache=False,
    )

    assert len(updated_file_cache) == 251
    assert published_album_names
    assert "Previously Indexed" in published_album_names[0]
    assert ["Album One", "Previously Indexed"] in published_album_names
    assert published_album_names[-1] == ["Album One", "Album Two"]
    assert sorted(str(getattr(album, "name", "") or "") for album in library_state["albums"]) == [
        "Album One",
        "Album Two",
    ]
    assert str(previous_track) not in library_state["file_cache"]


def test_scan_library_file_cache_aggregates_configured_roots_in_order(tmp_path: Path, monkeypatch):
    first_root = tmp_path / "Main Library"
    second_root = tmp_path / "New Arrivals"
    first_track = first_root / "Artist A" / "Album A" / "song-a.mp3"
    second_track = second_root / "Artist B" / "Album B" / "song-b.mp3"
    first_track.parent.mkdir(parents=True)
    second_track.parent.mkdir(parents=True)
    first_track.write_bytes(b"a")
    second_track.write_bytes(b"bb")

    monkeypatch.setattr(
        library_indexing,
        "read_metadata_for_file",
        lambda path: {
            "path": str(path),
            "title": path.stem,
            "album": path.parent.name,
            "artist": path.parent.parent.name,
            "album_artist": path.parent.parent.name,
            "track_number": None,
            "disc_number": None,
            "disc_number_raw": None,
            "year": 2000,
            "release_date": "2000-01-01",
            "edition": "",
            "album_rating": 0,
            "duration_seconds": 180,
            "mtime": path.stat().st_mtime,
            "size": path.stat().st_size,
            "cover_path": None,
        },
    )

    library_state = {"file_cache": {}, "albums": [], "separate_release_keys": set()}
    updated_file_cache, _ = library_indexing.scan_library_file_cache(
        library_state,
        roots=[first_root, second_root],
        supported_extensions={".mp3"},
        image_extensions={".jpg"},
        exception_overrides={},
    )

    assert list(updated_file_cache) == [str(first_track), str(second_track)]
    assert library_state["scan_total"] == 2
    assert library_state["scan_album_folders_total"] == 2


def test_scan_library_file_cache_persists_root_provenance_for_each_indexed_file(tmp_path: Path, monkeypatch):
    main_root = tmp_path / "Main Library"
    arrivals_root = tmp_path / "New Arrivals"
    main_track = main_root / "Artist A" / "Album A" / "song-a.mp3"
    arrivals_track = arrivals_root / "Artist B" / "Album B" / "song-b.mp3"
    main_track.parent.mkdir(parents=True)
    arrivals_track.parent.mkdir(parents=True)
    main_track.write_bytes(b"a")
    arrivals_track.write_bytes(b"b")

    monkeypatch.setattr(
        library_indexing,
        "read_metadata_for_file",
        lambda path: {
            "path": str(path),
            "title": path.stem,
            "album": path.parent.name,
            "artist": path.parent.parent.name,
            "album_artist": path.parent.parent.name,
            "track_number": None,
            "disc_number": None,
            "disc_number_raw": None,
            "year": 2000,
            "release_date": "2000-01-01",
            "edition": "",
            "album_rating": 0,
            "duration_seconds": 180,
            "mtime": path.stat().st_mtime,
            "size": path.stat().st_size,
            "cover_path": None,
        },
    )

    updated_file_cache, _ = library_indexing.scan_library_file_cache(
        {"file_cache": {}, "albums": [], "separate_release_keys": set()},
        roots=[main_root, arrivals_root],
        supported_extensions={".mp3"},
        image_extensions={".jpg"},
        exception_overrides={},
        root_definitions=[
            {"id": "main-1", "path": str(main_root), "category": "main_library_roots"},
            {"id": "arrivals-1", "path": str(arrivals_root), "category": "new_arrivals_roots"},
        ],
    )

    assert updated_file_cache[str(main_track)]["library_root_id"] == "main-1"
    assert updated_file_cache[str(main_track)]["library_root_category"] == "main_library"
    assert updated_file_cache[str(arrivals_track)]["library_root_id"] == "arrivals-1"
    assert updated_file_cache[str(arrivals_track)]["library_root_category"] == "new_arrivals"


def test_cache_aware_scan_resolves_root_provenance_once_per_track_folder(
    tmp_path: Path,
    monkeypatch,
):
    main_root = tmp_path / "Main Library"
    arrivals_root = tmp_path / "New Arrivals"
    album_folders = [
        main_root / "Artist A" / "Album A",
        arrivals_root / "Artist B" / "Album B",
    ]
    discovered = []
    existing_file_cache = {}
    for album_index, album_folder in enumerate(album_folders):
        for track_index in range(18):
            path = album_folder / f"track-{track_index + 1:02d}.mp3"
            entry = {
                "path": str(path),
                "title": path.stem,
                "album": album_folder.name,
                "artist": album_folder.parent.name,
                "album_artist": album_folder.parent.name,
                "track_number": track_index + 1,
                "disc_number": 1,
                "year": 2026,
                "release_date": None,
                "embedded_cue": None,
                "codec": None, "bitrate": None, "sample_rate": None, "bit_depth": None,
                "mtime": 1.0,
                "size": album_index + 1,
                "cover_path": None,
                "compilation_tag": None,
                "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION,
            }
            existing_file_cache[str(path)] = entry
            discovered.append(
                (
                    path,
                    SimpleNamespace(
                        st_mtime=entry["mtime"],
                        st_size=entry["size"],
                    ),
                )
            )

    roots = [
        {"id": "main-1", "path": str(main_root), "category": "main_library_roots"},
        {"id": "arrivals-1", "path": str(arrivals_root), "category": "new_arrivals_roots"},
    ]
    root_match_calls = []

    def match_root(configured_roots, path):
        root_match_calls.append(path)
        return configured_roots[0] if path.parent == album_folders[0] else configured_roots[1]

    monkeypatch.setattr(
        library_indexing,
        "_discover_music_files_with_stats",
        lambda *_args, **_kwargs: (discovered, 2, 54),
    )
    monkeypatch.setattr(
        library_indexing,
        "root_definition_for_path",
        match_root,
    )
    monkeypatch.setattr(
        library_indexing,
        "find_cover_for_track_folder",
        lambda *_args, **_kwargs: None,
    )

    updated_file_cache, _ = library_indexing.scan_library_file_cache(
        {
            "file_cache": existing_file_cache,
            "albums": [object()],
        },
        roots=[main_root, arrivals_root],
        supported_extensions={".mp3"},
        image_extensions={".jpg"},
        exception_overrides={},
        root_definitions=roots,
    )

    # Once per track folder, plus once per root for CUE source discovery.
    assert root_match_calls == [
        album_folders[0] / "track-01.mp3",
        album_folders[1] / "track-01.mp3",
        main_root.resolve(strict=False),
        arrivals_root.resolve(strict=False),
    ]
    assert {
        entry["library_root_id"]
        for entry in updated_file_cache.values()
    } == {"main-1", "arrivals-1"}
def test_scan_rejects_shared_art_for_multiple_releases_in_one_folder(tmp_path: Path, monkeypatch):
    folder = tmp_path / "Loose tracks"
    folder.mkdir()
    first = folder / "first.mp3"
    second = folder / "second.mp3"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    Image.new("RGB", (200, 200), "blue").save(folder / "AlbumArt_{GUID}_Large.jpg")

    monkeypatch.setattr(
        library_indexing,
        "read_metadata_for_file",
        lambda path: {
            "path": str(path), "album": f"{path.stem} album",
            "album_artist": f"{path.stem} artist", "artist": f"{path.stem} artist",
            "title": path.stem, "mtime": path.stat().st_mtime, "size": path.stat().st_size,
        },
    )

    updated, _ = library_indexing.scan_library_file_cache(
        {}, roots=[folder], supported_extensions={".mp3"}, image_extensions={".jpg"},
        exception_overrides={},
        root_definitions=[{"id": "loose", "path": str(folder), "category": "hoard_roots"}],
    )

    assert set(updated) == {str(first), str(second)}
    assert all(entry["cover_path"] is None for entry in updated.values())


def test_discover_cue_sources_reads_contained_external_single_and_multi_file_programs(tmp_path):
    from music_app.services.library_indexing import discover_cue_sources

    fixture_root = Path(__file__).parent / "fixtures" / "cue_programs"
    for name in ("single-image.cue", "multi-file.cue"):
        (tmp_path / name).write_bytes((fixture_root / name).read_bytes())
    media = []
    for name in ("album.flac", "disc1.flac", "disc2.flac"):
        path = tmp_path / name
        path.write_bytes(b"synthetic audio")
        media.append(path)

    discovered = discover_cue_sources(
        tmp_path,
        [tmp_path / "single-image.cue", tmp_path / "multi-file.cue", tmp_path / "single-image.cue", *media],
        supported_extensions={".flac"},
    )

    assert [(candidate.source_kind, candidate.source_identity) for candidate in discovered] == [
        ("external", "multi-file.cue"),
        ("external", "single-image.cue"),
    ]
    assert [[path.name for path in candidate.media_paths] for candidate in discovered] == [
        ["disc1.flac", "disc2.flac"],
        ["album.flac"],
    ]
    assert all(candidate.source_bytes and len(candidate.revision_sha256) == 64 for candidate in discovered)
    assert all(not candidate.program.problems for candidate in discovered)


@pytest.mark.parametrize(
    ("file_ref", "create_name", "problem"),
    [
        ("../outside.flac", "outside.flac", "escapes"),
        (r"C:\\outside.flac", None, "absolute"),
        ("missing.flac", None, "missing"),
        ("notes.txt", "notes.txt", "unsupported"),
    ],
)
def test_discover_cue_sources_rejects_uncontained_missing_and_unsupported_media(
    tmp_path, file_ref, create_name, problem,
):
    from music_app.services.library_indexing import discover_cue_sources

    root = tmp_path / "root"
    root.mkdir()
    if create_name:
        target = (tmp_path if file_ref.startswith("..") else root) / create_name
        target.write_bytes(b"fixture")
    cue = root / "bad.cue"
    cue.write_text(
        f'FILE "{file_ref}" WAVE\n  TRACK 01 AUDIO\n    INDEX 01 00:00:00\n',
        encoding="utf-8",
    )

    [candidate] = discover_cue_sources(root, [cue], supported_extensions={".flac"})

    assert candidate.media_paths == ()
    assert any(problem in message.lower() for message in candidate.program.problems)
    assert str(tmp_path) not in " ".join(candidate.program.problems)


_RENAMED_SHEET = (
    'PERFORMER "Sheet Artist"\nTITLE "Sheet Album"\nFILE "{name}" WAVE\n'
    '  TRACK 01 AUDIO\n    TITLE "First"\n    INDEX 01 00:00:00\n'
    '  TRACK 02 AUDIO\n    TITLE "Second"\n    INDEX 01 00:10:00\n'
)


@pytest.mark.parametrize("sheet_name", ["Concert.cue", "Concert.flac.cue"])
def test_a_sheet_whose_file_line_names_no_file_plays_the_folders_one_image(tmp_path, sheet_name):
    # A CUE sheet always wins: an image renamed after its sheet was written still plays as the sheet's tracks.
    from music_app.services.library_indexing import discover_cue_sources

    image = tmp_path / "Concert.flac"
    image.write_bytes(b"synthetic audio")
    sheet = tmp_path / sheet_name
    sheet.write_text(_RENAMED_SHEET.format(name="Concert.by.uploader.flac"), encoding="utf-8")
    (tmp_path / "rip.log").write_text("log", encoding="utf-8")

    [candidate] = discover_cue_sources(tmp_path, [sheet], metadata_by_path={str(image): {"duration_seconds": 20}},
                                       supported_extensions={".flac"})

    assert candidate.media_paths == (image.resolve(),)
    assert candidate.program.problems == ()
    assert candidate.program.files == ("Concert.flac",)
    assert [(track.source_ref, track.start_frame, track.end_frame) for track in candidate.program.tracks] == [
        ("Concert.flac", 0, 750), ("Concert.flac", 750, 1500)]


def test_a_sheet_whose_file_line_names_no_file_never_guesses_between_two_images(tmp_path):
    from music_app.services.library_indexing import discover_cue_sources

    for name in ("Concert.flac", "Encore.flac"):
        (tmp_path / name).write_bytes(b"synthetic audio")
    sheet = tmp_path / "Concert.cue"
    sheet.write_text(_RENAMED_SHEET.format(name="Concert.by.uploader.flac"), encoding="utf-8")

    [candidate] = discover_cue_sources(tmp_path, [sheet], supported_extensions={".flac"})

    assert candidate.media_paths == ()
    assert any("missing" in problem.lower() for problem in candidate.program.problems)


def test_discover_cue_sources_reads_embedded_text_from_existing_metadata(tmp_path):
    from music_app.services.library_indexing import discover_cue_sources

    audio = tmp_path / "image.flac"
    audio.write_bytes(b"synthetic audio")
    text = 'FILE "image.flac" WAVE\n  TRACK 01 AUDIO\n    INDEX 01 00:00:00\n'

    [candidate] = discover_cue_sources(
        tmp_path,
        [audio],
        metadata_by_path={str(audio): {"embedded_cue": text}},
        supported_extensions={".flac"},
    )

    assert candidate.source_kind == "embedded"
    assert candidate.source_identity == "image.flac#embedded-cue"
    assert candidate.source_bytes == text.encode("utf-8")
    assert candidate.media_paths == (audio.resolve(),)


_EMBEDDED_SHEET = (
    'TITLE "Tagged Album"\nFILE "Concert.iso.wv" WAVE\n'
    '  TRACK 01 AUDIO\n    TITLE "Tagged First"\n    INDEX 01 00:01:00\n'
    '  TRACK 02 AUDIO\n    TITLE "Tagged Second"\n    INDEX 01 00:10:00\n'
)


@pytest.mark.parametrize("passed", ["sheet and image", "image only"])
def test_an_external_sheet_wins_over_the_images_embedded_sheet(tmp_path, passed):
    # One image, two sheets: its folder's .cue and a cuesheet in its own tags. The album shows one track set,
    # the external sheet's; the embedded one is never a candidate, whichever paths the pass reads.
    from music_app.services.library_indexing import discover_cue_sources

    image = tmp_path / "Concert.iso.wv"
    image.write_bytes(b"synthetic audio")
    sheet = tmp_path / "Concert.cue"
    sheet.write_text(_RENAMED_SHEET.format(name="Concert.iso.wv"), encoding="utf-8")
    metadata = {str(image): {"duration_seconds": 20, "embedded_cue": _EMBEDDED_SHEET}}

    found = discover_cue_sources(tmp_path, [sheet, image] if passed == "sheet and image" else [image],
                                 metadata_by_path=metadata, supported_extensions={".wv"})

    assert [(item.source_kind, item.source_identity) for item in found] == (
        [("external", "Concert.cue")] if passed == "sheet and image" else [])


def test_an_embedded_sheet_plays_its_image_when_no_external_sheet_does(tmp_path):
    from music_app.services.library_indexing import discover_cue_sources

    image = tmp_path / "Concert.iso.wv"
    image.write_bytes(b"synthetic audio")
    (tmp_path / "Other.cue").write_text(_RENAMED_SHEET.format(name="Other.flac"), encoding="utf-8")
    (tmp_path / "Other.flac").write_bytes(b"synthetic audio")

    [candidate] = discover_cue_sources(
        tmp_path, [image], metadata_by_path={str(image): {"duration_seconds": 20, "embedded_cue": _EMBEDDED_SHEET}},
        supported_extensions={".wv", ".flac"})

    assert (candidate.source_kind, [track.title for track in candidate.program.tracks]) == (
        "embedded", ["Tagged First", "Tagged Second"])


def test_discover_cue_sources_reports_non_audio_program_without_media_projection(tmp_path):
    from music_app.services.library_indexing import discover_cue_sources

    fixture = Path(__file__).parent / "fixtures" / "cue_programs" / "non-audio.cue"
    cue = tmp_path / fixture.name
    cue.write_bytes(fixture.read_bytes())
    (tmp_path / "data.bin").write_bytes(b"data")

    [candidate] = discover_cue_sources(tmp_path, [cue], supported_extensions={".flac"})

    assert candidate.media_paths == ()
    assert any("non-audio" in problem.lower() for problem in candidate.program.problems)


def test_discover_cue_sources_rejects_oversized_external_source_before_reading_it(tmp_path):
    from music_app.services.library_indexing import discover_cue_sources

    cue = tmp_path / "oversized.cue"
    cue.write_bytes(b"12345")

    [candidate] = discover_cue_sources(tmp_path, [cue], max_bytes=4)

    assert candidate.source_bytes == b""
    assert candidate.media_paths == ()
    assert candidate.program.problems == ("CUE source exceeds the size limit.",)


def test_full_scan_discovers_cue_without_projecting_it_as_playable_media(tmp_path, monkeypatch):
    album = tmp_path / "Artist" / "Album"
    album.mkdir(parents=True)
    audio = album / "image.flac"
    cue = album / "album.cue"
    audio.write_bytes(b"synthetic audio")
    cue.write_text(
        'FILE "image.flac" WAVE\n  TRACK 01 AUDIO\n    INDEX 01 00:00:00\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(library_indexing, "read_metadata_for_file", lambda path: {
        "path": str(path), "title": "Image", "album": "Album", "artist": "Artist",
        "album_artist": "Artist", "release_date": None, "compilation_tag": None,
        "embedded_cue": None, "mtime": path.stat().st_mtime, "size": path.stat().st_size,
        "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION, "cover_path": None,
        "duration_seconds": 2.0,
    })

    state = {"file_cache": {}}
    file_cache, _ = library_indexing.scan_library_file_cache(
        state,
        roots=[tmp_path],
        supported_extensions={".flac"},
        image_extensions={".jpg"},
        exception_overrides={},
        root_definitions=[{"id": "main", "path": str(tmp_path), "category": "main_library_roots"}],
    )

    assert set(file_cache) == {str(audio)}
    [candidate] = state["_cue_source_candidates"]
    assert candidate.root_id == "main"
    assert candidate.source_identity == "Artist/Album/album.cue"
    assert candidate.media_paths == (audio.resolve(),)
    assert candidate.program.tracks[0].end_frame == 150


def test_scan_reports_files_the_folder_cover_rule_changed_without_a_disk_change(tmp_path: Path):
    # Owner, 2026-12-01: a quick scan publishes only what it reports changed. The shared-art rule runs after the
    # walk, so files whose cover it cleared are reported then, though their stat matched the cache.
    from music_app.services.metadata import FILE_METADATA_SCHEMA_VERSION

    folder = tmp_path / "Loose tracks"
    folder.mkdir()
    art = folder / "AlbumArt_{GUID}_Large.jpg"
    Image.new("RGB", (200, 200), "blue").save(art)
    previous = {}
    for name in ("first", "second"):
        path = folder / f"{name}.mp3"
        path.write_bytes(name.encode())
        previous[str(path)] = {
            "path": str(path), "mtime": path.stat().st_mtime, "size": path.stat().st_size,
            "album": f"{name} album", "album_artist": f"{name} artist", "artist": f"{name} artist",
            "title": name, "cover_path": str(art), "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION,
            "release_date": None, "compilation_tag": None, "embedded_cue": None,
            "codec": None, "bitrate": None, "sample_rate": None, "bit_depth": None,
        }
    reports = []

    updated, _ = library_indexing.scan_library_file_cache(
        {"file_cache": previous, "albums": [object()]}, roots=[folder], supported_extensions={".mp3"},
        image_extensions={".jpg"}, exception_overrides={},
        root_definitions=[{"id": "loose", "path": str(folder), "category": "hoard_roots"}],
        on_entries_ready=lambda root_id, folders, complete, changed: reports.append((root_id, set(changed))),
    )

    assert all(entry["cover_path"] is None for entry in updated.values())
    assert ("loose", set()) in reports, "the walk itself changed nothing"
    assert ("loose", set(previous)) in reports, "the rule's files are reported changed once it ran"


def test_interleave_by_disk_alternates_disks_and_keeps_each_disk_order(tmp_path: Path):
    stats = SimpleNamespace(st_mtime=1.0, st_size=1)
    d_files = [(tmp_path / "d" / f"{index}.mp3", stats) for index in range(3)]
    n_files = [(tmp_path / "n" / f"{index}.mp3", stats) for index in range(2)]
    keys = {"d": "disk:6", "n": "disk:7"}
    disk_key_for = lambda path: keys[path.parent.name]

    interleaved = library_indexing._interleave_by_disk(d_files + n_files, disk_key_for)

    assert [item[0] for item in interleaved] == [
        d_files[0][0], n_files[0][0], d_files[1][0], n_files[1][0], d_files[2][0],
    ]
    assert library_indexing._interleave_by_disk(d_files, disk_key_for) == d_files


def test_root_disk_key_lookup_uses_the_longest_matching_root(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(library_indexing, "physical_disk_key", lambda root: f"disk-of:{Path(root).name}")
    lookup = library_indexing._root_disk_key_lookup([tmp_path, tmp_path / "Nested"])
    assert lookup(tmp_path / "Nested" / "a.mp3") == "disk-of:Nested"
    assert lookup(tmp_path / "Other" / "a.mp3") == f"disk-of:{tmp_path.name}"
    assert lookup(Path("Z:/elsewhere/a.mp3")) == ""


def test_scan_rereads_unchanged_files_from_a_historical_reader_version(tmp_path: Path, monkeypatch):
    from music_app.services import metadata

    path = tmp_path / "a.mp3"
    stat = SimpleNamespace(st_mtime=1.0, st_size=2)
    stored = {"path": str(path), "mtime": 1.0, "size": 2, "title": "Stored", "metadata_schema_version": 5}
    changed = tmp_path / "b.mp3"
    changed_stored = {**stored, "path": str(changed), "mtime": 0.5}
    reads = []

    def read_metadata(read_path):
        reads.append(read_path.name)
        return {"path": str(read_path), "mtime": 1.0, "size": 2, "title": "Read", "artists": ["A"],
                "is_compilation": None, "compilation_tag": None,
                "metadata_schema_version": metadata.FILE_METADATA_SCHEMA_VERSION}

    monkeypatch.setattr(library_indexing, "read_metadata_for_file", read_metadata)
    entries = {
        entry_path.name: entry
        for entry_path, _stat, _existing, entry, _read in library_indexing._ordered_scan_metadata_entries(
            {"scan_generation": 1, "scan_in_progress": True},
            [(path, stat), (changed, stat)],
            {str(path): stored, str(changed): changed_stored},
            expected_scan_generation=1,
        )
    }

    # Historical versions changed derivations broadly: both files are re-read in full.
    assert reads == ["a.mp3", "b.mp3"]
    assert entries["a.mp3"]["title"] == entries["b.mp3"]["title"] == "Read"
    assert entries["a.mp3"]["metadata_schema_version"] == metadata.FILE_METADATA_SCHEMA_VERSION


def test_scan_repairs_unchanged_v6_credits_without_reading_and_reads_changed_files(tmp_path: Path, monkeypatch):
    from music_app.services import metadata

    stat = SimpleNamespace(st_mtime=1.0, st_size=2)
    unchanged, changed = tmp_path / "a.mp3", tmp_path / "b.mp3"
    stored = {
        "path": str(unchanged), "mtime": 1.0, "size": 2, "title": "Stored", "album_artist": "Album Artist",
        "artist": "??", "artists": ["??"], "metadata_schema_version": 6, "release_date": None, "compilation_tag": None,
    }
    reads = []

    def read_metadata(read_path):
        reads.append(read_path.name)
        return {"path": str(read_path), "mtime": 1.0, "size": 2, "title": "Read", "artists": ["A"],
                "release_date": None, "compilation_tag": None, "embedded_cue": None, "codec": "MP3",
                "bitrate": 320_000, "sample_rate": 44_100, "bit_depth": None,
                "metadata_schema_version": metadata.FILE_METADATA_SCHEMA_VERSION}

    monkeypatch.setattr(library_indexing, "read_metadata_for_file", read_metadata)
    entries = {
        entry_path.name: (entry, was_read)
        for entry_path, _stat, _existing, entry, was_read in library_indexing._ordered_scan_metadata_entries(
            {"scan_generation": 1, "scan_in_progress": True},
            [(unchanged, stat), (changed, stat)],
            {str(unchanged): stored, str(changed): {**stored, "path": str(changed), "mtime": 0.5}},
            expected_scan_generation=1,
        )
    }

    # The CUE and audio fields never force a re-read of an unchanged file.
    assert reads == ["b.mp3"]
    repaired, was_read = entries["a.mp3"]
    assert was_read is False
    assert (repaired["title"], repaired["artist"], repaired["artists"]) == ("Stored", "Album Artist", ["Album Artist"])
    assert metadata.file_metadata_schema_is_current(repaired) is True
    assert "embedded_cue" not in repaired and "codec" not in repaired
    assert entries["b.mp3"][0]["codec"] == "MP3"


def test_scan_reports_each_album_folder_once_whole_and_each_root_once(tmp_path: Path, monkeypatch):
    main, empty = tmp_path / "Main", tmp_path / "Empty"
    tracks = [
        main / "Artist" / "Box" / "CD1" / "01.mp3", main / "Artist" / "Box" / "CD2" / "01.mp3",
        main / "Artist" / "Single" / "01.mp3", main / "Artist" / "Single" / "02.mp3",
    ]
    for track in tracks:
        track.parent.mkdir(parents=True, exist_ok=True)
        track.write_bytes(b"audio")
    empty.mkdir()
    unchanged = tracks[3]
    previous = {str(unchanged): {
        "path": str(unchanged), "mtime": unchanged.stat().st_mtime, "size": unchanged.stat().st_size,
        # Current under schema v9: no stored version upgrades to v9 without a file read.
        "title": "02", "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION, "release_date": None,
        "compilation_tag": None, "embedded_cue": None,
        "codec": None, "bitrate": None, "sample_rate": None, "bit_depth": None,
    }}
    monkeypatch.setattr(library_indexing, "read_metadata_for_file", lambda path: {
        "path": str(path), "title": path.stem, "album": path.parent.name,
        "mtime": path.stat().st_mtime, "size": path.stat().st_size,
    })
    reports = []

    library_indexing.scan_library_file_cache(
        {"file_cache": previous, "albums": [object()]},
        roots=[main, empty],
        supported_extensions={".mp3"},
        image_extensions=set(),
        exception_overrides={},
        root_definitions=[{"id": "main", "path": str(main)}, {"id": "empty", "path": str(empty)}],
        on_entries_ready=lambda root_id, folders, complete, changed: reports.append(
            (root_id, {Path(folder).name: sorted(Path(path).parent.name for path in entries)
                       for folder, entries in folders.items()}, complete, sorted(Path(path).name for path in changed))
        ),
    )

    main_reports = [report for report in reports if report[0] == "main"]
    # The two-disc album arrives once, whole; the reused file is not "changed".
    assert sorted(
        ((folders, changed) for _root, folders, _complete, changed in main_reports),
        key=lambda report: list(report[0]),
    ) == [
        ({"Box": ["CD1", "CD2"]}, ["01.mp3", "01.mp3"]),
        ({"Single": ["Single", "Single"]}, ["01.mp3"]),
    ]
    assert [complete for _root, _folders, complete, _changed in main_reports] == [False, True]
    assert ("empty", {}, True, []) in reports


def test_quick_scan_publishes_an_unchanged_file_whose_stored_credits_the_upgrade_repairs(tmp_path: Path, monkeypatch):
    """A quick scan publishes only folders it reports changed: an unchanged v6 entry whose "??" credit the
    file-free upgrade repairs is changed (its album republishes), a version-only upgrade is not."""
    main = tmp_path / "Main"
    lost, clean = main / "Lost" / "01.mp3", main / "Clean" / "01.mp3"
    for track in (lost, clean):
        track.parent.mkdir(parents=True, exist_ok=True)
        track.write_bytes(b"audio")

    def stored(path, credit):
        return {
            "path": str(path), "mtime": path.stat().st_mtime, "size": path.stat().st_size, "title": "01",
            "album": path.parent.name, "album_artist": "Album Artist", "artist": credit, "artists": [credit],
            "metadata_schema_version": 6, "release_date": None, "compilation_tag": None,
        }

    def no_read(path):
        raise AssertionError(f"unchanged file read: {path}")

    monkeypatch.setattr(library_indexing, "read_metadata_for_file", no_read)
    reports = []
    updated, _last_scan = library_indexing.scan_library_file_cache(
        {"file_cache": {str(lost): stored(lost, "??"), str(clean): stored(clean, "Album Artist")}, "albums": [object()]},
        roots=[main],
        supported_extensions={".mp3"},
        image_extensions=set(),
        exception_overrides={},
        root_definitions=[{"id": "main", "path": str(main)}],
        on_entries_ready=lambda root_id, folders, complete, changed: reports.append(set(changed)),
    )

    assert set().union(*reports) == {str(lost)}
    assert updated[str(lost)]["artists"] == ["Album Artist"]
    assert updated[str(clean)]["metadata_schema_version"] == FILE_METADATA_SCHEMA_VERSION


def test_quick_scan_rereads_an_untagged_image_its_folders_cue_sheet_names(tmp_path: Path, monkeypatch):
    """CUE-ARTIST-01 (owner, sandbox1): "still nothing finds album haven" for the CUE test album. Its WAV image
    carries no tags; the artist and album live only in the .cue. The database copy had stored that WAV as an
    untagged file (production reads no CUE sheets), and a quick scan reused the unchanged entry, so the CUE's
    PERFORMER and TITLE never reached the album: its tracks stayed under Unknown Artist. An untagged file beside a
    CUE sheet is read again; a tagged one, and an untagged one in a folder without a sheet, are still reused."""
    main = tmp_path / "Main"
    image = main / "Album Haven Synthetic Test" / "Four Tone" / "AlbumHaven-CUE-4-Tone.wav"
    tagged = main / "Tagged" / "Album" / "Image.wav"
    loose = main / "Loose" / "01.wav"
    for track in (image, tagged, loose):
        track.parent.mkdir(parents=True, exist_ok=True)
        track.write_bytes(b"audio")
    for wav in (image, tagged):
        (wav.parent / "sheet.cue").write_text(
            'PERFORMER "Album Haven Synthetic Test"\nTITLE "Four Tone CUE Boundary Fixture"\n'
            f'FILE "{wav.name}" WAVE\n  TRACK 01 AUDIO\n    TITLE "Thin Low Sine"\n    INDEX 01 00:00:00\n',
            encoding="utf-8",
        )

    def stored(path, album, album_artist):
        return {
            "path": str(path), "mtime": path.stat().st_mtime, "size": path.stat().st_size, "title": path.stem,
            "album": album, "album_artist": album_artist, "artist": album_artist, "artists": [album_artist],
            "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION, "release_date": None, "compilation_tag": None,
        }

    read_paths = []

    def read(path):
        read_paths.append(path)
        return stored(path, "Four Tone CUE Boundary Fixture", "Album Haven Synthetic Test")

    monkeypatch.setattr(library_indexing, "read_metadata_for_file", read)
    reports = []
    updated, _last_scan = library_indexing.scan_library_file_cache(
        {
            "file_cache": {
                str(image): stored(image, "", "Unknown Artist"),
                str(tagged): stored(tagged, "Album", "Tagged"),
                str(loose): stored(loose, "", "Unknown Artist"),
            },
            "albums": [object()],
        },
        roots=[main],
        supported_extensions={".wav"},
        image_extensions=set(),
        exception_overrides={},
        root_definitions=[{"id": "main", "path": str(main)}],
        on_entries_ready=lambda root_id, folders, complete, changed: reports.append(set(changed)),
    )

    assert read_paths == [image]
    assert set().union(*reports) == {str(image)}
    assert updated[str(image)]["album_artist"] == "Album Haven Synthetic Test"
    assert updated[str(image)]["album"] == "Four Tone CUE Boundary Fixture"


def _front_scan_album(tmp_path):
    folder = tmp_path / "Example Band - Harbour Lights"
    (folder / "Scans").mkdir(parents=True)
    front = folder / "Scans" / "front.png"
    Image.new("RGB", (600, 600), "red").save(front)
    return folder, front


def _resolve_cover(entry, folder):
    enriched = library_indexing.enrich_library_file_entry(
        entry, path=folder / "01.mp3", root_definition={"id": "root", "category": "main"}, image_extensions={".png"},
    )
    return enriched["cover_path"], enriched["local_cover_width"]


@pytest.mark.parametrize("choice, replaced", [
    ({}, True), ({"cover_selection_origin": "automatic"}, True),
    ({"cover_selection_origin": "user"}, False), ({"cover_selection_provenance": "explicit"}, False),
])
def test_a_later_picture_in_the_album_folder_replaces_the_front_scan_unless_it_was_chosen(tmp_path, choice, replaced):
    folder, front = _front_scan_album(tmp_path)
    assert _resolve_cover({}, folder) == (str(front), 600)
    entry = {"cover_path": str(front), **choice}
    assert _resolve_cover(entry, folder) == (str(front), 600)
    Image.new("RGB", (400, 400), "blue").save(folder / "cover.png")
    assert _resolve_cover(entry, folder) == ((str(folder / "cover.png"), 400) if replaced else (str(front), 600))


def test_a_scan_in_use_is_not_dropped_or_changed_for_another_scan(tmp_path):
    folder, front = _front_scan_album(tmp_path)
    booklet = front.with_name("booklet.png")
    Image.new("RGB", (500, 500), "red").save(booklet)
    assert _resolve_cover({"cover_path": str(booklet)}, folder) == (str(booklet), 500)
    front.unlink()
    assert _resolve_cover({"cover_path": str(booklet)}, folder) == (str(booklet), 500)
    booklet.unlink()
    assert _resolve_cover({"cover_path": str(booklet)}, folder) == (None, None)


@pytest.mark.parametrize("origin, replaced", [("automatic", True), ("user", False)])
def test_a_reread_song_takes_the_later_picture_over_an_automatic_front_scan(tmp_path, monkeypatch, origin, replaced):
    folder, front = _front_scan_album(tmp_path)
    song = folder / "01.mp3"
    song.write_bytes(b"song")
    monkeypatch.setattr(library_indexing, "read_metadata_for_file", lambda path: {
        "path": str(path), "mtime": path.stat().st_mtime, "size": path.stat().st_size, "album": "Harbour Lights",
        "album_artist": "Example Band", "artist": "Example Band", "title": "One", "cover_path": None,
    })

    def scan(entry):
        updated, _ = library_indexing.scan_library_file_cache(
            {"file_cache": {str(song): entry}}, roots=[folder], supported_extensions={".mp3"},
            image_extensions={".png"}, exception_overrides={}, use_existing_cache=False,
        )
        return updated[str(song)]

    entry = scan({})
    assert (entry["cover_path"], entry["local_cover_width"]) == (str(front), 600)
    entry["cover_selection_origin"] = origin
    assert scan(entry)["cover_path"] == str(front)
    Image.new("RGB", (400, 400), "blue").save(folder / "cover.png")
    later = scan(entry)
    assert later["cover_selection_origin"] == origin
    assert (later["cover_path"], later["local_cover_width"]) == (
        (str(folder / "cover.png"), 400) if replaced else (str(front), 600)
    )


def test_one_front_scan_is_no_cover_for_several_albums_of_a_folder(tmp_path, monkeypatch):
    folder, _front = _front_scan_album(tmp_path)
    for name in ("first", "second"):
        (folder / f"{name}.mp3").write_bytes(b"song")
    monkeypatch.setattr(library_indexing, "read_metadata_for_file", lambda path: {
        "path": str(path), "mtime": path.stat().st_mtime, "size": path.stat().st_size, "album": f"{path.stem} album",
        "album_artist": f"{path.stem} band", "artist": f"{path.stem} band", "title": path.stem,
    })
    updated, _ = library_indexing.scan_library_file_cache(
        {}, roots=[folder], supported_extensions={".mp3"}, image_extensions={".png"}, exception_overrides={},
    )
    assert [entry["cover_path"] for entry in updated.values()] == [None, None]
