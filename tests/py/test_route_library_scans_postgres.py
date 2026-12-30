"""Library-table rows a request makes Postgres read, measured on a real library at both registered sizes
(BI-20, audit 2026-12-09): the tag editor's fold decision, folder files and save, Fetch cover, Fetch unsuccessful
covers, a missing album's re-scan and Keep, and reverting a version exception.

Each request runs on a throwaway Postgres library grown by cloned filler albums. The registry budgets only
`scanned_rows` here, which must not grow; statements and filesystem work stay proved
by each route's own contract with stand-ins.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.made_up_song_files import use_made_up_song_files
from tests.py.bounded_interactions import OperationCounts
from tests.py.live_library_contracts import counting_library_sql, live_app, measure_live_scans, seed_scaled_library
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)


def _album(fixture, *titles: str, artist: str = "Broadcast") -> list[dict[str, object]]:
    return [
        {**fixture.entry(f"{artist}/Tender Buttons/{number:02d} - {title}.flac", artist=artist, album="Tender Buttons"),
         "album_artist": artist, "title": title, "track_number": number}
        for number, title in enumerate(titles, 1)
    ]


def _album_key(fixture, title: str = "Tender Buttons") -> str:
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute(
            "select album_key from library.local_albums where title = %s", (title,),
        ).fetchone()["album_key"]


def _album_payload(key: str, tracks: list[dict[str, object]]) -> dict[str, object]:
    return {"key": key, "name": "Tender Buttons", "album_artist": "Broadcast",
            "tracks": [{"path": track["path"], "title": track["title"]} for track in tracks]}


def _post(app, path: str, payload: dict[str, object] | None = None):
    from tests.py.asgi_testing import decode_json, run_asgi_request

    status, _headers, body = run_asgi_request(app, "POST", path, json_body=payload if payload is not None else {})
    return status, decode_json(body)


def test_live_fold_decision_reads_only_the_edited_album(watcher_repair_inventory, tmp_path, monkeypatch):
    fixture = watcher_repair_inventory
    tracks = _album(fixture, "I Found the F", "Black Cat")

    def run(album_count: int) -> OperationCounts:
        seed_scaled_library(fixture, album_count, tracks)
        app = live_app(fixture, tmp_path / f"fold-{album_count}", monkeypatch)
        counts = OperationCounts()
        with counting_library_sql(monkeypatch, counts):
            status, body = _post(app, "/utilities/tag-editor/fold-decision", {
                "updates": {tracks[0]["path"]: {"album": "Tender Buttons (Demos)"}},
            })
        assert status == 200, body
        assert body["albums"], body
        return counts

    measure_live_scans("py:routes/api_wave_a_asgi_routes.py#tag_editor_fold_decision", run)


def test_live_folder_files_reads_only_the_selected_album(watcher_repair_inventory, tmp_path, monkeypatch):
    fixture = watcher_repair_inventory
    tracks = _album(fixture, "I Found the F", "Black Cat")

    def run(album_count: int) -> OperationCounts:
        seed_scaled_library(fixture, album_count, tracks)
        app = live_app(fixture, tmp_path / f"folder-{album_count}", monkeypatch)
        album = _album_payload(_album_key(fixture), tracks)
        counts = OperationCounts()
        with counting_library_sql(monkeypatch, counts):
            status, body = _post(app, "/utilities/tag-editor/folder-files", {
                "album": album, "source_path": tracks[0]["path"],
            })
        assert status == 200, body
        assert body["ok"] is True, body
        return counts

    measure_live_scans("py:routes/api_wave_a_asgi_routes.py#tag_editor_folder_files", run)


def test_live_edit_tags_saves_only_the_edited_album(watcher_repair_inventory, tmp_path, monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes
    from music_app.services.save_tasks import save_task_result

    fixture = watcher_repair_inventory
    tracks = _album(fixture, "I Found the F", "Black Cat")
    # The tag writer is media I/O outside this measure; it reports the fields it wrote.
    monkeypatch.setattr(api_wave_a_asgi_routes, "_apply_repairs_worker", lambda path, repairs: (path, True, sorted(repairs)))
    use_made_up_song_files(monkeypatch)

    def run(album_count: int) -> OperationCounts:
        seed_scaled_library(fixture, album_count, tracks)
        app = live_app(fixture, tmp_path / f"edit-{album_count}", monkeypatch)
        album = _album_payload(_album_key(fixture), tracks)
        counts = OperationCounts()
        with counting_library_sql(monkeypatch, counts):
            status, body = _post(app, "/utilities/edit-tags", {
                "confirmed": True, "album": album,
                "updates": {tracks[0]["path"]: {"title": "I Found the F (Demo)"}},
            })
            assert status == 200, body
            assert save_task_result(body["save_task_id"])["status"] == "completed"
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            assert connection.execute(
                "select track.title from library.local_tracks track join library.local_track_files file "
                "on file.track_id = track.id where file.private_path = %s", (tracks[0]["path"],),
            ).fetchone()["title"] == "I Found the F (Demo)"
        return counts

    measure_live_scans("py:routes/api_wave_a_asgi_routes.py#utilities_edit_tags", run)


@pytest.fixture
def no_cover_provider(monkeypatch):
    """The cover provider (network) finds nothing; every search is recorded."""
    from music_app.services import cover_provider_cache, cover_refresh_provider

    monkeypatch.setattr(cover_provider_cache, "_PROCESS_CACHES", {})
    searches: list[tuple[str, str]] = []

    def search_remote_cover(*, artist, album, **_kwargs):
        searches.append((artist, album))
        return None, [{"status": "no_candidate"}]

    monkeypatch.setattr(cover_refresh_provider, "search_primary_remote_cover", search_remote_cover)
    return searches


def test_live_fetch_cover_reads_only_the_selected_album(
    watcher_repair_inventory, no_cover_provider, tmp_path, monkeypatch,
):
    fixture = watcher_repair_inventory
    tracks = _album(fixture, "I Found the F", "Black Cat")

    def run(album_count: int) -> OperationCounts:
        no_cover_provider.clear()
        seed_scaled_library(fixture, album_count, tracks)
        app = live_app(fixture, tmp_path / f"cover-{album_count}", monkeypatch)
        album_key = _album_key(fixture)
        counts = OperationCounts()
        with counting_library_sql(monkeypatch, counts):
            status, body = _post(app, "/utilities/fetch-cover", {"album": _album_payload(album_key, tracks)})
        assert status == 200, body
        # The album was read from Postgres, not from an in-memory copy the app does not hold.
        assert no_cover_provider == [("Broadcast", "Tender Buttons")]
        assert (body["updated_album"]["key"], len(body["updated_album"]["tracks"])) == (album_key, len(tracks))
        return counts

    measure_live_scans("py:routes/api_wave_d_asgi_routes.py#utilities_fetch_cover", run)


def test_live_fetch_unsuccessful_covers_reads_only_the_indexed_poor_art_albums(
    watcher_repair_inventory, no_cover_provider, tmp_path, monkeypatch,
):
    from music_app.services import state as state_service

    fixture = watcher_repair_inventory
    tracks = _album(fixture, "I Found the F")
    queued: list[tuple] = []
    monkeypatch.setattr(state_service, "_COVER_EXECUTOR", SimpleNamespace(submit=lambda work, *args: queued.append((work, args))))

    def run(album_count: int) -> OperationCounts:
        no_cover_provider.clear()
        seed_scaled_library(fixture, album_count, tracks)
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            # Every filler album has good art; only the edited one has none.
            connection.execute(
                "update library.local_albums set cover_path = 'cover.jpg', metadata = metadata || "
                "'{\"local_cover_width\": 1600, \"local_cover_height\": 1600}'::jsonb where title <> 'Tender Buttons'",
            )
        isolatedPostgres.settle_maintenance(fixture.setup_url)
        app = live_app(fixture, tmp_path / f"unsuccessful-{album_count}", monkeypatch)
        counts = OperationCounts()
        with counting_library_sql(monkeypatch, counts):
            status, body = _post(app, "/utilities/fetch-covers-unsuccessful", {"force_search": True})
            assert status == 200, body
            # The batch's preparation, then its worker, as the cover executor runs them.
            while queued:
                work, args = queued.pop(0)
                work(*args)
        assert no_cover_provider == [("Broadcast", "Tender Buttons")]
        return counts

    measure_live_scans("py:routes/api_wave_d_asgi_routes.py#utilities_fetch_covers_unsuccessful", run)


def _missing(fixture, tracks: list[dict[str, object]]) -> None:
    """The album's files are gone from disk and marked stale, as after a scan."""
    for track in tracks:
        Path(track["path"]).unlink()
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            "update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,stale}', 'true'::jsonb) "
            "where private_path = any(%s)", ([track["path"] for track in tracks],),
        )


def test_live_rescan_missing_album_reads_only_that_album(watcher_repair_inventory, tmp_path, monkeypatch):
    from music_app.services.missing_album_rescan import MissingAlbumSearches

    fixture = watcher_repair_inventory

    def run(album_count: int) -> OperationCounts:
        tracks = _album(fixture, "I Found the F")
        seed_scaled_library(fixture, album_count, tracks)
        _missing(fixture, tracks)
        album_key = _album_key(fixture)
        app = live_app(fixture, tmp_path / f"rescan-{album_count}", monkeypatch)
        # The watcher's reconciliation and the background search, as a running watcher provides them.
        reconciled: list[object] = []
        app.state.reconcile_library_paths = lambda *args, **kwargs: reconciled.append((args, kwargs))
        app.state.missing_album_searches = MissingAlbumSearches(start=lambda _key, _run: None)
        counts = OperationCounts()
        with counting_library_sql(monkeypatch, counts):
            status, body = _post(app, f"/api/library/albums/{album_key}/rescan")
        assert status in (200, 202), body
        return counts

    measure_live_scans("py:routes/api_wave_a_asgi_routes.py#rescan_missing_album", run)


def test_live_keep_missing_album_reads_only_that_album(watcher_repair_inventory, tmp_path, monkeypatch):
    fixture = watcher_repair_inventory

    def run(album_count: int) -> OperationCounts:
        tracks = _album(fixture, "I Found the F")
        seed_scaled_library(fixture, album_count, tracks)
        _missing(fixture, tracks)
        album_key = _album_key(fixture)
        app = live_app(fixture, tmp_path / f"keep-{album_count}", monkeypatch)
        counts = OperationCounts()
        with counting_library_sql(monkeypatch, counts):
            status, body = _post(app, f"/api/library/albums/{album_key}/keep-missing")
        assert status == 200, body
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            assert connection.execute(
                "select metadata ? 'missing_kept_reason' as kept from library.local_albums where album_key = %s",
                (album_key,),
            ).fetchone()["kept"]
        # The registered limit is what a library of 20 albums reads, its small tables whole. At library size the
        # album is read by key, so a whole-table read there fails here even while it stays under that limit.
        if album_count >= 1000:
            assert counts.scanned_rows <= 10, f"Keep read {counts.scanned_rows} rows at {album_count} albums"
        return counts

    measure_live_scans("py:routes/api_wave_a_asgi_routes.py#keep_missing_album", run)


def test_live_revert_version_exception_reads_only_the_reverted_album(watcher_repair_inventory, tmp_path, monkeypatch):
    from music_app.services.ignored_versions import load_ignored_version_keys, save_ignored_version_keys

    fixture = watcher_repair_inventory
    tracks = _album(fixture, "I Found the F")

    def run(album_count: int) -> OperationCounts:
        seed_scaled_library(fixture, album_count, tracks)
        album_key = _album_key(fixture)
        save_ignored_version_keys(fixture.config, {album_key})
        app = live_app(fixture, tmp_path / f"revert-{album_count}", monkeypatch)
        counts = OperationCounts()
        with counting_library_sql(monkeypatch, counts):
            status, body = _post(app, "/utilities/rules/version-exceptions/revert", {"album_key": album_key})
        assert status == 200, body
        assert album_key not in load_ignored_version_keys(fixture.config)
        return counts

    measure_live_scans("py:routes/api_wave_a_asgi_routes.py#revert_version_exception", run)
