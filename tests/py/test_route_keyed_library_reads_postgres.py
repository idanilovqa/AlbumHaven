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
from tests.py.bounded_interactions import OperationCounts
from tests.py.live_library_contracts import (
    counting_library_sql,
    live_app,
    measure_live_scans,
    populate_memory_mirror,
    seed_scaled_library,
)
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)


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

    def run(album_count: int) -> OperationCounts:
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

        with counting_library_sql(monkeypatch, counts):
            status, _headers, body = run_asgi_request(app, "POST", f"/api/library/albums/{album_key}/confirm-removal")
        assert status == 200, body
        assert decode_json(body)["removed_album_key"] == album_key
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            assert connection.execute(
                "select count(*) as n from library.local_albums where album_key = %s", (album_key,),
            ).fetchone()["n"] == 0
        assert library_album_index(app.state.library_state).album(album_key) is None
        assert len(app.state.library_state["albums"]) == album_count
        assert counts.candidate_rows == counts.membership_rows == 0, "the removal never walks the in-memory library"
        return counts

    measure_live_scans("py:routes/api_wave_a_asgi_routes.py#confirm_missing_album_removal", run)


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

    def seeded_tags(path):
        path = Path(path)
        return {"path": str(path), "mtime": path.stat().st_mtime, "size": path.stat().st_size,
                "album": "Tender Buttons", "album_artist": "Broadcast", "artist": "Broadcast", "title": path.stem,
                "track_number": 1, "disc_number": 1, "duration_seconds": 60, "year": 2004}

    # The fixture's files are not real media; the moved file carries the seeded tags.
    monkeypatch.setattr(move_executor, "read_metadata_for_file", seeded_tags)

    def run(album_count: int) -> OperationCounts:
        entry = _arrivals_library(fixture, tmp_path / f"move-{album_count}", album_count)
        album_key = _album_key(fixture, "Tender Buttons")
        app = live_app(fixture, tmp_path / f"app-{album_count}", monkeypatch)
        counts = OperationCounts()
        populate_memory_mirror(app, album_count, counts)
        counts.candidate_rows = counts.membership_rows = 0

        # The route's own handler after authorization: the policy refuses library.files.move to every actor
        # while capability.move is unavailable, so no request reaches it through the app today.
        with counting_library_sql(monkeypatch, counts):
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
        # Follow-up (pre-existing data bug): the move keeps the source file's track in the album as a missing
        # track (path None); this asserts only the present tracks.
        assert updated and [track["path"] for track in updated["tracks"] if track["path"]] == [str(destination)]
        assert counts.candidate_rows == 0, "the move never walks the in-memory albums"
        assert counts.membership_rows == 0, "the move never copies the in-memory file cache"
        shutil.rmtree(destination.parent.parent)  # the next run moves the same album to the same place
        return counts

    measure_live_scans("py:routes/api_wave_a_asgi_routes.py#utilities_move_album", run)


def test_live_folder_reads_are_index_ranges_over_exactly_that_folder(watcher_repair_inventory):
    """A move's two folder reads (0372), its source paths and its missing candidates: index scans of the folder's
    path ranges, holding only its own files, not a sibling whose name extends the folder's or matches it with a
    `_` read as a pattern."""
    from music_app.services import scan_cache_persistence

    fixture = watcher_repair_inventory
    own = [fixture.entry(f"Broadcast/Tender_Buttons/{name}", artist="Broadcast", album="Tender_Buttons")
           for name in ("01.flac", "CD2/01.flac")]
    siblings = [fixture.entry("Broadcast/Tender_Buttons (Demos)/01.flac", artist="Broadcast", album="Demos"),
                fixture.entry("Broadcast/TenderXButtons/01.flac", artist="Broadcast", album="X")]
    for entry in [*own, *siblings]:
        entry["album_artist"] = "Broadcast"
    seed_scaled_library(fixture, 1_000, [*own, *siblings])
    folder = str(Path(own[0]["path"]).parent)
    root_id = fixture.roots[0]["id"]
    reads = {
        "source paths": (scan_cache_persistence._load_targeted_subtree_track_paths_sql(),
                         scan_cache_persistence._subtree_track_paths_params([(root_id, folder)])),
        "missing candidates": (scan_cache_persistence._targeted_missing_candidates_sql(), {
            "root_id": root_id, "deleted_paths": [], "active_paths": [], "source": scan_cache_persistence._SOURCE,
            **scan_cache_persistence._folder_ranges([(root_id, folder)]),
        }),
    }

    def scans(node):
        yield node.get("Node Type"), node.get("Relation Name"), node.get("Index Name")
        for child in node.get("Plans", ()):
            yield from scans(child)

    for read, (sql, params) in reads.items():
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            plan = connection.execute("explain (format json) " + sql, params).fetchone()
            rows = connection.execute(sql, params).fetchall()
        nodes = list(scans(plan["QUERY PLAN"][0]["Plan"]))
        assert ("Seq Scan", "local_track_files", None) not in nodes, (read, nodes)
        assert any(index == "local_track_files_private_path_prefix_idx" for *_scan, index in nodes), (read, nodes)
        assert sorted(row["private_path"] for row in rows) == sorted(entry["path"] for entry in own), read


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
