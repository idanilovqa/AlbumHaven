"""Bounded-interaction contracts for the duplicate-copy preview and removal routes.

Each contract drives the real route through ASGI at the registry's small and
production library sizes. Only the Postgres seams are replaced: the one keyed
read of the album's stored copy listing with its files' rows and, for a removal,
the inventory retirement commit. Rebuilding the Problematic Files detail counts
as a builder call. The folder checks, the walk of the selected copy, staging
and deletion are real and counted: opening the Delete dialog touches no disk.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from music_app.services.duplicate_copy_retirement import stored_modified_at
from tests.py.asgi_testing import decode_json, run_asgi_request
from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
from tests.py.filesystem_operation_counting import count_filesystem_and_media
from tests.py.in_process_route_proofs import in_process_proof
from tests.py.test_library_route_bounded_contracts import library_app  # noqa: F401 - fixture

_ALBUM_KEY = "synthetic artist::duplicated album"
_TRACKS = 6


def _row(file_id: int, root_id: int, root: Path, path: Path) -> dict[str, object]:
    stat = path.stat()
    return {
        "id": file_id, "track_id": file_id + 1000, "library_root_id": root_id, "private_path": str(path),
        "modified_at": stored_modified_at(stat.st_mtime), "file_size_bytes": stat.st_size,
        "last_seen_at": datetime.now(timezone.utc), "root_path": str(root), "configured_root_id": f"root-{root_id}",
        "is_active": True, "scan_cache_stale": False, "source": "runtime_scan_cache",
    }


def _duplicated_library(base: Path, album_count: int) -> tuple[list[dict[str, object]], list[str], Path]:
    """`album_count` sibling albums plus one album held in two roots; returns the album's file rows,
    the selected copy's paths, and the selected copy's folder."""
    roots = [(base / "main").resolve(), (base / "hoard").resolve()]
    for index in range(album_count):
        sibling = roots[0] / f"Artist {index:05d}" / "Album"
        sibling.mkdir(parents=True)
        (sibling / "01.flac").write_bytes(b"track")
    rows, copies = [], []
    for root_id, root in enumerate(roots, 1):
        copy = root / "Synthetic Artist" / "Duplicated Album"
        copy.mkdir(parents=True)
        (copy / "cover.jpg").write_bytes(b"cover")
        paths = []
        for number in range(1, _TRACKS + 1):
            track = copy / f"{number:02d}.flac"
            track.write_bytes(b"audio")
            paths.append(track)
            rows.append(_row(len(rows) + 1, root_id, root, track))
        copies.append((copy, paths))
    selected_folder, selected_paths = copies[1]
    return rows, [str(path) for path in selected_paths], selected_folder


def _listing(rows):
    """The album's stored copy listing (its duplicate result, one copy per folder) beside each listed file's row
    and its copy folder's stored file counts (migration 0362): six tracks and a cover."""
    folders: dict[Path, list[dict[str, object]]] = {}
    for row in rows:
        folders.setdefault(Path(str(row["private_path"])).parent, []).append(row)
    return [
        {"listed_album_key": _ALBUM_KEY, "source_index": source_index, "track_index": track_index,
         "listed_path": row["private_path"], "listed_stray_copy": False, "listed_year": "2007",
         "folder_counted": True, "folder_audio_file_count": _TRACKS, "folder_other_file_count": 1, **row}
        for source_index, folder_rows in enumerate(folders.values(), 1)
        for track_index, row in enumerate(folder_rows, 1)
    ]


class _AlbumRows:
    """The Postgres read of the album's stored copy listing and its files: a single keyed query."""

    def __init__(self, rows, counts):
        self._rows, self._counts = rows, counts

    def __enter__(self):
        self._counts["counts"].count("pool_leases")
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, query, params):
        self._counts["counts"].count("sql_statements")
        assert "library.album_duplicate_results" in query and params["album_keys"] == [_ALBUM_KEY]
        rows = _listing(self._rows)
        return type("_Result", (), {"fetchall": lambda _self: rows})()


def _rebuild_detail(current):
    def rebuild(_config, _key):
        # Rebuilding the Problematic Files detail to find the copies: never needed while the listing is stored.
        current["counts"].count("builder_calls")
        raise AssertionError("the Delete dialog rebuilt the Problematic Files detail")
    return rebuild


def _copy_ref(app, paths):
    from music_app.services.duplicate_copy_review import DuplicateCopyReferenceService

    return DuplicateCopyReferenceService(app.state.auth_policy_config).issue(
        library_id=1, album_key=_ALBUM_KEY, paths=paths,
    )


def test_duplicate_copy_preview_route_contract_reads_only_the_stored_listing_at_production_library_size(
    library_app, tmp_path, monkeypatch,
):
    from music_app.services import duplicate_copy_preview

    current: dict[str, object] = {}
    monkeypatch.setattr(duplicate_copy_preview, "pooled_connection", lambda _url: _AlbumRows(current["rows"], current))
    monkeypatch.setattr(duplicate_copy_preview, "problematic_duplicate_sources", _rebuild_detail(current))

    def run(album_count: int) -> OperationCounts:
        rows, selected_paths, _folder = _duplicated_library(tmp_path / f"library-{album_count}", album_count)
        current["rows"] = rows
        copy_ref = _copy_ref(library_app, selected_paths)

        def request():
            status, _headers, body = run_asgi_request(
                library_app, "GET", "/utilities/problematic-files/duplicate-copy-preview",
                query={"album_key": _ALBUM_KEY, "copy_ref": copy_ref},
            )
            assert status == 200, body
            preview = decode_json(body)["preview"]
            # From the library's rows only: every file the folder deletion removes, read from the stored counts.
            assert (preview["folder_name"], preview["folder_audio_file_count"], preview["folder_other_file_count"],
                    preview["surviving_copy_count"]) == ("Duplicated Album", _TRACKS, 1, 1)
            assert "other_file_count" not in preview

        current["counts"] = OperationCounts()
        request()
        counts = current["counts"] = OperationCounts()
        with count_filesystem_and_media(monkeypatch, counts):
            request()
        return counts

    measure_scale_pair(
        run=run, **in_process_proof("py:routes/api_read_asgi_routes.py#utilities_duplicate_copy_preview"),
    )


def test_duplicate_copy_remove_route_contract_removes_only_the_selected_copy_at_production_library_size(
    library_app, tmp_path, monkeypatch,
):
    from music_app.services import duplicate_copy_preview
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    current: dict[str, object] = {}
    retired: list[tuple[int, ...]] = []
    monkeypatch.setattr(duplicate_copy_preview, "pooled_connection", lambda _url: _AlbumRows(current["rows"], current))
    monkeypatch.setattr(duplicate_copy_preview, "problematic_duplicate_sources", _rebuild_detail(current))

    def persist(_self, *, confirmed_duplicate_removal, **_publication):
        # The inventory retirement commit for exactly the confirmed copy's files.
        current["counts"].count("transactions")
        retired.append(tuple(item.file_id for item in confirmed_duplicate_removal.selected_files))
        return {"retired_file_count": len(confirmed_duplicate_removal.selected_files)}

    monkeypatch.setattr(PostgresScanCacheAdapter, "persist_targeted_inventory_mutation", persist)

    def run(album_count: int) -> OperationCounts:
        base = tmp_path / f"library-{album_count}"
        counts = OperationCounts()
        # The uncounted first removal settles process-wide setup; the counted one removes a fresh copy.
        for attempt in ("warm", "counted"):
            rows, selected_paths, folder = _duplicated_library(base / attempt, album_count)
            current.update(rows=rows, counts=OperationCounts())
            copy_ref = _copy_ref(library_app, selected_paths)
            status, _headers, body = run_asgi_request(
                library_app, "GET", "/utilities/problematic-files/duplicate-copy-preview",
                query={"album_key": _ALBUM_KEY, "copy_ref": copy_ref},
            )
            assert status == 200, body
            confirmation_ref = decode_json(body)["preview"]["confirmation_ref"]
            if attempt == "counted":
                current["counts"] = counts

            def request():
                status, _headers, body = run_asgi_request(
                    library_app, "POST", "/utilities/problematic-files/duplicate-copy-remove",
                    json_body={"album_key": _ALBUM_KEY, "copy_ref": copy_ref,
                               "confirmation_ref": confirmation_ref, "confirmed": True},
                )
                assert status == 200, body
                assert decode_json(body)["result"]["retired_file_count"] == _TRACKS
                assert not folder.exists()
                assert retired[-1] == tuple(row["id"] for row in rows[_TRACKS:])

            if attempt == "warm":
                request()
            else:
                with count_filesystem_and_media(monkeypatch, counts):
                    request()
        return counts

    measure_scale_pair(
        run=run, **in_process_proof("py:routes/api_wave_a_asgi_routes.py#utilities_remove_duplicate_copy"),
    )


def _split_library(base: Path, album_count: int) -> tuple[list[dict[str, object]], Path, Path]:
    """`album_count` sibling albums plus one album split over two roots (odd tracks kept, even ones elsewhere);
    returns its folder sources as the Problematic Files detail lists them, the kept and the other folder."""
    roots = [(base / "main").resolve(), (base / "hoard").resolve()]
    for index in range(album_count):
        sibling = roots[0] / f"Artist {index:05d}" / "Album"
        sibling.mkdir(parents=True)
        (sibling / "01.flac").write_bytes(b"track")
    folders = [roots[0] / "Synthetic Artist" / "Split Album", roots[1] / "Split Album (rest)"]
    sources = []
    for folder, numbers in zip(folders, (range(1, _TRACKS + 1, 2), range(2, _TRACKS + 1, 2))):
        folder.mkdir(parents=True)
        tracks = []
        for number in numbers:
            path = folder / f"{number:02d} - Song {number}.flac"
            path.write_bytes(b"audio")
            tracks.append({"path": str(path), "title": f"Song {number}", "track_number": number, "disc_number": 1})
        sources.append({"folder_path": str(folder), "tracks": tracks})
    return sources, folders[0], folders[1]


def test_album_combine_route_contract_moves_only_the_albums_other_folder_at_production_library_size(
    library_app, tmp_path, monkeypatch,
):
    import contextlib

    from music_app.services import cache, folder_file_counts, gallery_projection_postgres, library_roots
    from music_app.services import postgres_connections
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    current: dict[str, object] = {}

    class Result:
        rowcount = 1

        def __init__(self, rows):
            self._rows = rows

        def fetchone(self):
            return self._rows[0] if self._rows else None

        def fetchall(self):
            return list(self._rows)

    class Connection:
        """The database the relocation and the track-id read reach: each statement and lease counted."""

        def execute(self, query, params=None):
            current["counts"].count("sql_statements")
            if "local_track_files where private_path = any" in query:
                return Result([{"private_path": path, "track_id": index + 1}
                               for index, path in enumerate(params["paths"])])
            if "returning id" in query.casefold():
                return Result([{"id": 9}])
            if "select revision from moved" in query:
                return Result([{"revision": 1}])  # begin_file_change: its locks and the inventory revision
            return Result([])

    @contextlib.contextmanager
    def lease(_database_url, **_options):
        current["counts"].count("pool_leases")
        current["counts"].count("transactions")
        yield Connection()

    def detail(_self, album_key):
        # The album's Problematic Files detail, read by key (once to check the request, once under the reservation).
        current["counts"].count("sql_statements")
        assert album_key == _ALBUM_KEY
        return {"folder_sources": current["sources"]}

    def persist(_config, *, root_id, active_file_entries, moves):
        current["counts"].count("transactions")
        assert moves == (), "the relocation repointed the rows already"
        current["published"] = sorted(active_file_entries)
        return {"affected_album_keys": [_ALBUM_KEY]}

    def count_folders(_store, _request, reading=None):
        # Each moved file's two folder counts, one keyed write.
        current["counts"].count("transactions")

    monkeypatch.setattr(PostgresLibraryBrowseRepository, "build_problematic_file_detail_payload", detail)
    monkeypatch.setattr(cache, "persist_moved_album_inventory_for_config", persist)
    monkeypatch.setattr(postgres_connections, "leased_connection", lease)
    monkeypatch.setattr(folder_file_counts.FolderFileCountStore, "record_request", count_folders)
    monkeypatch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain",
                        lambda _config, **_options: current.setdefault("drains", []).append(_ALBUM_KEY))

    def run(album_count: int) -> OperationCounts:
        counts = OperationCounts()
        for attempt in ("warm", "counted"):
            base = tmp_path / f"library-{album_count}" / attempt
            sources, kept, other = _split_library(base, album_count)
            monkeypatch.setattr(library_roots, "get_library_roots", lambda _config, base=base: [
                {"id": "main", "path": str((base / "main").resolve())},
                {"id": "hoard", "path": str((base / "hoard").resolve())}])
            current.update(sources=sources, counts=OperationCounts() if attempt == "warm" else counts, drains=[])
            keep_ref = _copy_ref(library_app, [track["path"] for track in sources[0]["tracks"]])

            def request():
                status, _headers, body = run_asgi_request(
                    library_app, "POST", "/utilities/problematic-files/album-combine",
                    json_body={"album_key": _ALBUM_KEY, "keep_ref": keep_ref, "confirmed": True},
                )
                assert status == 200, body
                assert decode_json(body)["moved"] == _TRACKS // 2
                assert sorted(path.name for path in kept.iterdir()) == [
                    f"{number:02d} - Song {number}.flac" for number in range(1, _TRACKS + 1)]
                assert not other.exists()
                assert current["published"] == sorted(str(kept / f"{n:02d} - Song {n}.flac") for n in (2, 4, 6))
                assert current["drains"] == [_ALBUM_KEY], "one keyed relation drain, queued"

            if attempt == "warm":
                request()
            else:
                with count_filesystem_and_media(monkeypatch, counts):
                    request()
        return counts

    measure_scale_pair(
        run=run, **in_process_proof("py:routes/api_wave_a_asgi_routes.py#utilities_combine_album_folders"),
    )
