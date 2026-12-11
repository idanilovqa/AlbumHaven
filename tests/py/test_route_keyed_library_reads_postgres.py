"""Routes that act on one album read it by key from Postgres, never by walking the in-memory library
(audit 2026-12-09: H24 move-album, H25 confirm-removal, L15 Fetch unsuccessful covers).

Each runs on a throwaway Postgres library while the in-memory mirror is populated at the same size with
collections that count every album or file entry a request walks or copies.
"""
from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import OperationCounts, counting_live_sql
from tests.py.live_library_contracts import (
    live_app,
    populate_memory_mirror,
    print_scan_breakdown,
    seed_scaled_library,
)
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

_SMALL, _LARGE = 20, 1_000


def _album_key(fixture, title: str) -> str:
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute(
            "select album_key from library.local_albums where title = %s", (title,),
        ).fetchone()["album_key"]


def _mirror_album(key: str, paths: list[str]) -> SimpleNamespace:
    return SimpleNamespace(key=key, tracks=[SimpleNamespace(path=path) for path in paths])


def test_live_confirm_removal_removes_the_album_by_key_without_walking_the_library(
    watcher_repair_inventory, tmp_path, monkeypatch,
):
    from music_app.services.library_album_index import library_album_index, replace_library_albums
    from tests.py.asgi_testing import decode_json, run_asgi_request

    fixture = watcher_repair_inventory
    gone = {**fixture.entry("Gone/Away/01.flac", artist="Gone", album="Away"), "album_artist": "Gone"}
    measured: dict[int, OperationCounts] = {}

    for album_count in (_SMALL, _LARGE):
        Path(gone["path"]).write_bytes(b"media fixture")
        seed_scaled_library(fixture, album_count, [gone])
        Path(gone["path"]).unlink()
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute(
                "update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,stale}', "
                "'true'::jsonb) where private_path = %s", (gone["path"],),
            )
        album_key = _album_key(fixture, "Away")
        app = live_app(fixture, tmp_path / f"app-{album_count}", monkeypatch)
        app.state.library_watch_health_service = SimpleNamespace(root_allows_destructive_reconciliation=lambda _root: True)
        counts = OperationCounts()
        populate_memory_mirror(app, album_count, counts)
        # The mirror holds the removed album too, as after a scan.
        replace_library_albums(app.state.library_state, (), (_mirror_album(album_key, [gone["path"]]),),
                               sort_key=lambda album: str(album.key))
        counts.candidate_rows = counts.membership_rows = 0

        with counting_live_sql(counts):
            status, _headers, body = run_asgi_request(app, "POST", f"/api/library/albums/{album_key}/confirm-removal")
        assert status == 200, body
        assert decode_json(body)["removed_album_key"] == album_key
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            assert connection.execute(
                "select count(*) as n from library.local_albums where album_key = %s", (album_key,),
            ).fetchone()["n"] == 0
        assert library_album_index(app.state.library_state).album(album_key) is None
        assert len(app.state.library_state["albums"]) == album_count
        print_scan_breakdown("confirm-removal", album_count, counts)
        measured[album_count] = counts

    small, large = measured[_SMALL], measured[_LARGE]
    assert small.candidate_rows == large.candidate_rows == 0, "the removal never walks the in-memory albums"
    assert small.membership_rows == large.membership_rows == 0
    # Postgres rows are printed, not yet budgeted: the removal's scoped relation publication reads every
    # alias/family entry (local_relation_projection_entries and _compatibility_entries, 4,000 rows each at
    # 1,000 albums), work of the relation journal's owner that a BI-20 budget for this route must wait on.


def _arrivals_library(fixture, tmp_path: Path, album_count: int) -> dict[str, object]:
    """A scaled library with one album in a New Arrivals root that moves to the hoard."""
    arrivals = {"id": "repair-arrivals", "path": str(tmp_path / "Arrivals"), "category": "new_arrivals_roots"}
    # The seeding scan observes the arrivals root too.
    fixture.roots[2:] = [arrivals]
    track = Path(arrivals["path"]) / "Broadcast" / "Tender Buttons" / "01 - I Found the F.flac"
    track.parent.mkdir(parents=True, exist_ok=True)
    track.write_bytes(b"media fixture")
    entry = {
        "path": str(track), "mtime": track.stat().st_mtime, "size": track.stat().st_size,
        "album": "Tender Buttons", "album_artist": "Broadcast", "artist": "Broadcast", "title": track.stem,
        "track_number": 1, "disc_number": 1, "duration_seconds": 60, "year": 2004, "edition": "", "album_rating": 0,
        "library_root_id": arrivals["id"], "library_root_category": "new_arrivals", "exception_type": None,
    }
    roots = {"main_library_roots": [fixture.roots[0]], "hoarding_library_roots": [fixture.roots[1]],
             "new_arrivals_roots": [arrivals],
             "move_policy": {"preferred_main_write_root": fixture.roots[0]["id"], "move_new_arrivals_to": fixture.roots[1]["id"]}}
    seed_scaled_library(fixture, album_count, [entry], root_settings=roots)
    return entry


def test_live_move_album_reads_the_album_by_key_without_walking_the_library(
    watcher_repair_inventory, tmp_path, monkeypatch,
):
    from music_app.routes import api_wave_a_asgi_routes
    from music_app.services import move_executor
    from tests.py.asgi_testing import decode_json

    fixture = watcher_repair_inventory
    measured: dict[int, OperationCounts] = {}

    def seeded_tags(path):
        path = Path(path)
        return {"path": str(path), "mtime": path.stat().st_mtime, "size": path.stat().st_size,
                "album": "Tender Buttons", "album_artist": "Broadcast", "artist": "Broadcast", "title": path.stem,
                "track_number": 1, "disc_number": 1, "duration_seconds": 60, "year": 2004}

    # The fixture's files are not real media; the moved file carries the seeded tags.
    monkeypatch.setattr(move_executor, "read_metadata_for_file", seeded_tags)

    for album_count in (_SMALL, _LARGE):
        entry = _arrivals_library(fixture, tmp_path / f"move-{album_count}", album_count)
        album_key = _album_key(fixture, "Tender Buttons")
        app = live_app(fixture, tmp_path / f"app-{album_count}", monkeypatch)
        counts = OperationCounts()
        populate_memory_mirror(app, album_count, counts)
        counts.candidate_rows = counts.membership_rows = 0

        # The route's own handler after authorization: the policy refuses library.files.move to every actor
        # while capability.move is unavailable, so no request reaches it through the app today.
        with counting_live_sql(counts):
            response = api_wave_a_asgi_routes._utilities_move_album_response(SimpleNamespace(app=app), {
                "action": "move_to_hoard", "album_key": album_key, "confirmed": True,
            })
        payload = decode_json(response.body)
        assert response.status_code == 200, payload
        destination = (Path(fixture.roots[1]["path"]) / f"{date.today().year} Arrivals"
                       / "2004 - Broadcast - Tender Buttons" / Path(entry["path"]).name)
        assert payload["move_task"]["moved_track_paths"] == [str(destination)]
        assert destination.exists() and not Path(entry["path"]).exists()
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            assert connection.execute(
                "select count(*) as n from library.local_track_files where private_path = %s", (str(destination),),
            ).fetchone()["n"] == 1
        # A move of an album the mirror does not hold leaves the mirror alone, and the moved album the response
        # names is the one Postgres now holds at its new path.
        assert str(destination) not in app.state.library_state["file_cache"]
        updated = payload["updated_album"]
        assert updated and [track["path"] for track in updated["tracks"]] == [str(destination)], [
            {field: track.get(field) for field in ("key", "path", "title", "missing", "is_missing", "status")}
            for track in updated["tracks"]
        ]
        print_scan_breakdown("move-album", album_count, counts)
        measured[album_count] = counts
        shutil.rmtree(destination.parent.parent)  # the next run moves the same album to the same place

    small, large = measured[_SMALL], measured[_LARGE]
    assert small.candidate_rows == large.candidate_rows == 0, "the move never walks the in-memory albums"
    assert small.membership_rows == large.membership_rows == 0, "the move never copies the in-memory file cache"
    # Postgres rows are printed, not yet budgeted: the move's publication (persist_moved_album_inventory_for_config
    # in scan_cache_persistence) reads the whole root subtree by path prefix and two bootstrap-context
    # statements grow with the library (about 6,600 rows at 1,000 albums); the album read itself is keyed.


def test_live_unsuccessful_cover_candidates_are_the_indexed_poor_art_albums(watcher_repair_inventory):
    from music_app.services.state import unsuccessful_cover_candidate_entries

    fixture = watcher_repair_inventory
    poor = {**fixture.entry("Poor/Art/01.flac", artist="Poor", album="Art"), "album_artist": "Poor"}
    good = {**fixture.entry("Good/Art/01.flac", artist="Good", album="Sharp"), "album_artist": "Good"}
    seed_scaled_library(fixture, 3, [poor, good])
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            "update library.local_albums set cover_path = 'cover.jpg', metadata = metadata || "
            "'{\"local_cover_width\": 1600, \"local_cover_height\": 1600}'::jsonb where title <> 'Art'",
        )
        connection.execute(
            "update library.local_albums set cover_path = 'cover.jpg', metadata = metadata || "
            "'{\"local_cover_width\": 300, \"local_cover_height\": 300}'::jsonb where title = 'Art'",
        )

    entries = unsuccessful_cover_candidate_entries(fixture.config)

    assert set(entries) == {poor["path"]}, "only albums whose art is shorter than the repair edge are planned"
    assert entries[poor["path"]]["album"] == "Art"
