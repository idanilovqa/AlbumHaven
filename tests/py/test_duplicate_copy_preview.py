"""Focused contracts for path-free duplicate-copy deletion previews."""

from datetime import datetime, timezone
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.services.duplicate_copy_preview import (
    DuplicateCopyPreviewConflict,
    DuplicateCopyPreviewService,
)
from music_app.services.duplicate_copy_retirement import stored_modified_at
from music_app.services.duplicate_copy_review import DuplicateCopyReferenceService


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


class _Connection:
    def __init__(self, rows):
        self._rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def execute(self, _query, params):
        # The preview reads exactly the listed copies' files.
        paths = params.get("paths")
        return _Result([row for row in self._rows if paths is None or row["private_path"] in paths])


def _sources(rows, *, stray_paths=()):
    """The detail's duplicate sources: one per folder, its tracks named by path."""
    folders = {}
    for row in rows:
        path = Path(row["private_path"])
        folders.setdefault(path.parent, []).append({"path": str(path), "stray_copy": str(path) in stray_paths})
    return [{"folder_path": str(folder), "tracks": tracks} for folder, tracks in folders.items()]


def _row(file_id, root_id, root_path, path):
    stat = path.stat()
    now = datetime.now(timezone.utc)
    return {
        "id": file_id,
        "track_id": file_id + 100,
        "library_root_id": root_id,
        "private_path": str(path),
        # As the scan stores it (fromtimestamp rounds a half microsecond the other way).
        "modified_at": stored_modified_at(stat.st_mtime),
        "file_size_bytes": stat.st_size,
        "last_seen_at": now,
        "root_path": str(root_path),
        "configured_root_id": f"root-{root_id}",
        "is_active": True,
        "scan_cache_stale": False,
        "source": "runtime_scan_cache",
    }


def test_preview_binds_current_generation_and_reports_path_free_folder_counts(tmp_path):
    roots = [tmp_path / "main", tmp_path / "hoard"]
    files = []
    for root in roots:
        release = root / "Artist" / "Release"
        release.mkdir(parents=True)
        audio = release / "01.flac"
        audio.write_bytes(b"audio")
        files.append(audio)
    (files[0].parent / "cover.jpg").write_bytes(b"cover")
    rows = [_row(index, index, root, path) for index, (root, path) in enumerate(zip(roots, files), 1)]
    config = {"hmac": {"secret": "s" * 32, "key_version": 7}}
    copy_ref = DuplicateCopyReferenceService(config).issue(
        library_id=5,
        album_key="album:key",
        paths=[str(files[0])],
    )
    service = DuplicateCopyPreviewService(
        config, connect=lambda _url: _Connection(rows), load_duplicate_sources=lambda _key: _sources(rows),
    )

    preview = service.preview(library_id=5, album_key="album:key", copy_ref=copy_ref)

    # No stored listing names this album (the detail's sources): its folder's file counts are not stated.
    assert preview == {
        "folder_name": "Release",
        "indexed_audio_file_count": 1,
        "surviving_copy_count": 1,
        "confirmation_ref": preview["confirmation_ref"],
    }
    assert preview["confirmation_ref"].startswith("dcc1.7.")
    assert "private_path" not in json.dumps(preview)
    assert str(tmp_path) not in json.dumps(preview)
    confirmed = service.prepare(library_id=5, album_key="album:key", copy_ref=copy_ref).payload
    assert confirmed == {**preview, "other_file_count": 1}


def test_preview_rejects_stale_copy_reference_and_missing_survivor(tmp_path):
    root = tmp_path / "main"
    release = root / "Release"
    release.mkdir(parents=True)
    first = release / "01.flac"
    second = release / "02.flac"
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    config = {"hmac": {"secret": "s" * 32, "key_version": 7}}
    ref = DuplicateCopyReferenceService(config).issue(
        library_id=5,
        album_key="album:key",
        paths=[str(first)],
    )
    rows = [_row(1, 1, root, first), _row(2, 1, root, second)]
    service = DuplicateCopyPreviewService(
        config,
        connect=lambda _url: _Connection(rows),
        load_duplicate_sources=lambda _key: _sources(rows),
    )

    with pytest.raises(DuplicateCopyPreviewConflict, match="changed"):
        service.preview(library_id=5, album_key="album:key", copy_ref=ref)


def test_the_confirmed_delete_rejects_survivor_that_disappeared_after_inventory(tmp_path):
    roots = [tmp_path / "main", tmp_path / "hoard"]
    files = []
    for root in roots:
        release = root / "Release"
        release.mkdir(parents=True)
        audio = release / "01.flac"
        audio.write_bytes(b"audio")
        files.append(audio)
    rows = [_row(index, index, root, path) for index, (root, path) in enumerate(zip(roots, files), 1)]
    config = {"hmac": {"secret": "s" * 32, "key_version": 7}}
    ref = DuplicateCopyReferenceService(config).issue(
        library_id=5,
        album_key="album:key",
        paths=[str(files[0])],
    )
    files[1].unlink()
    service = DuplicateCopyPreviewService(
        config, connect=lambda _url: _Connection(rows), load_duplicate_sources=lambda _key: _sources(rows),
    )

    # The disk is checked when the delete is confirmed, and the folder that no longer matches is named.
    with pytest.raises(DuplicateCopyPreviewConflict, match='The folder "Release" changed'):
        service.prepare(library_id=5, album_key="album:key", copy_ref=ref)


def test_preview_never_scopes_an_entire_configured_library_root(tmp_path):
    roots = [tmp_path / "main", tmp_path / "hoard"]
    files = []
    for root in roots:
        root.mkdir()
        audio = root / "01.flac"
        audio.write_bytes(b"audio")
        files.append(audio)
    rows = [_row(index, index, root, path) for index, (root, path) in enumerate(zip(roots, files), 1)]
    config = {"hmac": {"secret": "s" * 32, "key_version": 7}}
    ref = DuplicateCopyReferenceService(config).issue(
        library_id=5,
        album_key="album:key",
        paths=[str(files[0])],
    )
    service = DuplicateCopyPreviewService(
        config, connect=lambda _url: _Connection(rows), load_duplicate_sources=lambda _key: _sources(rows),
    )

    with pytest.raises(DuplicateCopyPreviewConflict, match="changed"):
        service.preview(library_id=5, album_key="album:key", copy_ref=ref)


def _two_root_copies(tmp_path):
    roots = [tmp_path / "main", tmp_path / "hoard"]
    files = []
    for root in roots:
        release = root / "Artist" / "2023 - Release"
        release.mkdir(parents=True)
        audio = release / "01.flac"
        audio.write_bytes(b"audio")
        files.append(audio)
    return roots, files, [_row(index, index, root, path) for index, (root, path) in enumerate(zip(roots, files), 1)]


def test_preview_ignores_album_files_the_listed_copies_leave_out(tmp_path):
    """Owner, sandbox1 2026-12-05: deleting a listed copy failed with "inventory changed" although nothing
    changed. The album also held a file the copies leave out (here a stale row of a file gone from disk);
    the preview read the album's rows instead of the copies the detail listed and signed."""
    roots, files, rows = _two_root_copies(tmp_path)
    gone = roots[0] / "Artist" / "Old Rip" / "01.flac"
    stale = {**rows[0], "id": 3, "track_id": 103, "private_path": str(gone), "scan_cache_stale": True}
    config = {"hmac": {"secret": "s" * 32, "key_version": 7}}
    copy_ref = DuplicateCopyReferenceService(config).issue(library_id=5, album_key="album:key", paths=[str(files[1])])
    service = DuplicateCopyPreviewService(
        config,
        connect=lambda _url: _Connection([*rows, stale]),
        load_duplicate_sources=lambda key: _sources(rows) if key == "album:key" else [],
    )

    preview = service.prepare(library_id=5, album_key="album:key", copy_ref=copy_ref).payload

    assert (preview["indexed_audio_file_count"], preview["other_file_count"], preview["surviving_copy_count"]) == (1, 0, 1)


def test_the_confirmed_delete_still_rejects_a_listed_copy_that_changed_on_disk(tmp_path):
    _roots, files, rows = _two_root_copies(tmp_path)
    config = {"hmac": {"secret": "s" * 32, "key_version": 7}}
    copy_ref = DuplicateCopyReferenceService(config).issue(library_id=5, album_key="album:key", paths=[str(files[1])])
    files[1].write_bytes(b"re-encoded")
    service = DuplicateCopyPreviewService(
        config, connect=lambda _url: _Connection(rows), load_duplicate_sources=lambda _key: _sources(rows),
    )

    with pytest.raises(DuplicateCopyPreviewConflict, match='The folder "2023 - Release" changed'):
        service.prepare(library_id=5, album_key="album:key", copy_ref=copy_ref)


def test_preview_never_removes_a_guests_stray_copy(tmp_path):
    _roots, files, rows = _two_root_copies(tmp_path)
    config = {"hmac": {"secret": "s" * 32, "key_version": 7}}
    copy_ref = DuplicateCopyReferenceService(config).issue(library_id=5, album_key="album:key", paths=[str(files[1])])
    service = DuplicateCopyPreviewService(
        config,
        connect=lambda _url: _Connection(rows),
        load_duplicate_sources=lambda _key: _sources(rows, stray_paths={str(files[1])}),
    )

    with pytest.raises(DuplicateCopyPreviewConflict, match="changed"):
        service.preview(library_id=5, album_key="album:key", copy_ref=copy_ref)


def test_preview_route_requires_both_delete_actions_and_returns_no_store(monkeypatch):
    from music_app.routes import api_read_asgi_routes as routes

    required = []

    def require(action, **_options):
        async def check(_request):
            required.append(action)
        return check

    class Preview:
        def __init__(self, config):
            assert config["hmac"]["key_version"] == 7

        def preview(self, **values):
            assert values == {"library_id": 5, "album_key": "album:key", "copy_ref": "dcr1.7.token"}
            return {"indexed_audio_file_count": 1, "other_file_count": 0,
                    "surviving_copy_count": 1, "confirmation_ref": "dcc1.7.token"}

    monkeypatch.setattr(routes, "require_action", require)
    monkeypatch.setattr(routes, "DuplicateCopyPreviewService", Preview)
    request = SimpleNamespace(
        query_params={"album_key": "album:key", "copy_ref": "dcr1.7.token"},
        state=SimpleNamespace(current_actor=SimpleNamespace(current_library_id=5)),
        app=SimpleNamespace(state=SimpleNamespace(
            config={},
            auth_policy_config={"hmac": {"secret": "s" * 32, "key_version": 7}},
        )),
    )

    response = asyncio.run(routes.utilities_duplicate_copy_preview(request))

    assert required == ["library.inventory.manage", "library.covers.delete"]
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert json.loads(response.body) == {
        "ok": True,
        "preview": {"indexed_audio_file_count": 1, "other_file_count": 0,
                    "surviving_copy_count": 1, "confirmation_ref": "dcc1.7.token"},
    }


class _ListingConnection:
    """The keyed read of the album's stored copy listing (each listed file's row and its copy folder's stored
    file counts), and any write of folder file counts."""

    def __init__(self, rows, folder_files, writes):
        self._rows, self._folder_files, self._writes = rows, folder_files, writes

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def execute(self, query, params):
        if "insert into library.local_folder_file_counts" in query:
            self._writes.append(params)
            return _Result([])
        assert "library.album_duplicate_results" in query and "library.local_folder_file_counts" in query
        folders = {}
        for row in self._rows:
            folders.setdefault(Path(row["private_path"]).parent, []).append(row)
        listed = []
        for source_index, (folder, rows) in enumerate(folders.items(), 1):
            counts = self._folder_files.get(folder)
            for track_index, row in enumerate(rows, 1):
                listed.append({
                    "listed_album_key": "album:key", "source_index": source_index, "track_index": track_index,
                    "listed_path": row["private_path"], "listed_stray_copy": False, "listed_year": "2023",
                    "folder_counted": counts is not None,
                    "folder_audio_file_count": counts[0] if counts else 0,
                    "folder_other_file_count": counts[1] if counts else 0,
                    **row,
                })
        return _Result(listed)


def _no_disk(monkeypatch):
    import os

    def refuse(*_args, **_kwargs):
        raise AssertionError("opening the Delete dialog read the disk")

    for name in ("scandir", "stat", "lstat", "listdir"):
        monkeypatch.setattr(os, name, refuse)


def test_the_delete_dialog_states_every_file_its_folder_deletion_removes_from_the_stored_counts(tmp_path, monkeypatch):
    """Owner 2026-12-08: the dialog states at once, without reading the disk, the folder's audio files and every
    other file (cover, CUE sheet, log) the deletion removes, from the folder file counts the scan, the watcher
    and the one-time backfill keep (migration 0362)."""
    _roots, files, rows = _two_root_copies(tmp_path)
    for name in ("cover.jpg", "Release.cue", "rip.log"):
        (files[1].parent / name).write_bytes(b"x")
    config = {"hmac": {"secret": "s" * 32, "key_version": 7}, "SUPPORTED_EXTENSIONS": {".flac"}}
    copy_ref = DuplicateCopyReferenceService(config).issue(library_id=5, album_key="album:key", paths=[str(files[1])])
    stored = {files[0].parent: (1, 0), files[1].parent: (1, 3)}
    service = DuplicateCopyPreviewService(
        config, connect=lambda _url: _ListingConnection(rows, stored, []),
        load_duplicate_sources=lambda _key: pytest.fail("the stored listing names the album"),
    )

    with monkeypatch.context() as disk:
        _no_disk(disk)
        preview = service.preview(library_id=5, album_key="album:key", copy_ref=copy_ref)

    assert {key: value for key, value in preview.items() if key != "confirmation_ref"} == {
        "folder_name": "2023 - Release",
        "indexed_audio_file_count": 1,
        "folder_audio_file_count": 1,
        "folder_other_file_count": 3,
        "surviving_copy_count": 1,
    }
    assert str(tmp_path) not in json.dumps(preview)
    # The confirmed delete finds the folder as stated.
    confirmed = service.prepare(library_id=5, album_key="album:key", copy_ref=copy_ref).payload
    assert confirmed == {**preview, "other_file_count": 3}


def test_a_confirmation_is_for_the_folder_counts_its_dialog_stated(tmp_path):
    _roots, files, rows = _two_root_copies(tmp_path)
    config = {"hmac": {"secret": "s" * 32, "key_version": 7}, "SUPPORTED_EXTENSIONS": {".flac"}}
    copy_ref = DuplicateCopyReferenceService(config).issue(library_id=5, album_key="album:key", paths=[str(files[1])])
    stored = {files[0].parent: (1, 0), files[1].parent: (1, 0)}

    def preview():
        return DuplicateCopyPreviewService(
            config, connect=lambda _url: _ListingConnection(rows, stored, []),
        ).preview(library_id=5, album_key="album:key", copy_ref=copy_ref)

    shown = preview()["confirmation_ref"]
    stored[files[1].parent] = (1, 1)  # the watcher recorded a new cover after the dialog opened

    assert preview()["confirmation_ref"] != shown


def test_the_confirmed_delete_names_a_folder_whose_files_differ_from_the_stated_counts_and_records_them(tmp_path):
    """A file the counts missed (added while the watcher was off): the delete stops, names the folder, and stores
    what the walk read so the refreshed dialog states it."""
    _roots, files, rows = _two_root_copies(tmp_path)
    (files[1].parent / "Scans").mkdir()
    (files[1].parent / "Scans" / "back.jpg").write_bytes(b"x")
    config = {"hmac": {"secret": "s" * 32, "key_version": 7}, "SUPPORTED_EXTENSIONS": {".flac"}}
    copy_ref = DuplicateCopyReferenceService(config).issue(library_id=5, album_key="album:key", paths=[str(files[1])])
    writes = []
    service = DuplicateCopyPreviewService(config, connect=lambda _url: _ListingConnection(
        rows, {files[0].parent: (1, 0), files[1].parent: (1, 0)}, writes,
    ))

    with pytest.raises(DuplicateCopyPreviewConflict, match='The folder "2023 - Release" changed'):
        service.prepare(library_id=5, album_key="album:key", copy_ref=copy_ref)

    assert len(writes) == 1
    # Keyed as the database keys folders (Windows paths case-folded).
    written = {path.casefold(): counts for path, counts in zip(writes[0]["paths"], zip(writes[0]["audio"], writes[0]["other"]))}
    assert written == {str(files[1].parent).casefold(): (1, 0), str(files[1].parent / "Scans").casefold(): (0, 1)}
    assert [path.casefold() for path in writes[0]["scopes"]] == [str(files[1].parent).casefold()]
