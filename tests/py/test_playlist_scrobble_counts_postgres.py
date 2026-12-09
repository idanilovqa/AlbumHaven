"""Opening a playlist reads its tracks' scrobble counts by key (audit 2026-12-09, H10).

When a playlist's tracks carry no scrobble counts, the detail reads them from listen history: a listen counts
for a requested track by its track id, by the requested path itself, or by another name of the same track (its
track key or another of its files). That read once resolved names for every track and file of the library
first, so Postgres read the whole library for a playlist of four tracks. The contract opens the same playlist
in a small and a production-size library, through the real route and database, and counts the table rows read.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.asgi_testing import decode_json, run_asgi_request
from tests.py.bounded_interactions import OperationCounts, _checked_in_entries, measure_scale_pair
from tests.py.live_route_scans import add_filler_tracks, counting_postgres, live_asgi_app
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

INTERACTION = "py:routes/api_read_asgi_routes.py#view_data"
# The playlist detail's own reads, whatever the library size: its four tracks' names, their listens, and the
# rule rows the playlists surface reads. Measured 116 at 20 tracks (tiny tables are read whole) and 36 at
# 160,000; resolving every track's names instead read 480,018 rows at 160,000.
PLAYLIST_SCANNED_ROWS = 150
EXPECTED_COUNTS = {"Listened by id": 2, "Listened by key": 1, "Listened by path": 1, "Measured elsewhere": 0}


@pytest.fixture
def playlist_library(watcher_repair_inventory, tmp_path, monkeypatch):
    from music_app.services.current_actor import ActorState, CurrentActor, LibraryRelationship

    fixture = watcher_repair_inventory
    entries = [fixture.entry(f"Owner/Album/{number:02d}.flac") for number in range(1, 6)]
    fixture.seed(*entries)
    paths = [entry["path"] for entry in entries]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        context = connection.execute(
            "select b.account_id, l.id as library_id from app.bootstrap_owners b join library.libraries l "
            "on l.owner_account_id = b.account_id and l.name = 'Local Library' and l.library_kind = 'local' "
            "where b.owner_key = 'local-bootstrap-owner'"
        ).fetchone()
        connection.execute(
            "insert into library.library_memberships (library_id, account_id, membership_role) "
            "values (%s, %s, 'owner') on conflict (library_id, account_id) do nothing",
            (context["library_id"], context["account_id"]),
        )
        tracks = {row["private_path"]: row for row in connection.execute(
            "select f.private_path, t.id, t.track_key from library.local_track_files f "
            "join library.local_tracks t on t.id = f.track_id where f.private_path = any(%s)", (paths,),
        ).fetchall()}
        played = datetime(2026, 12, 1, tzinfo=timezone.utc)
        listens = [
            # By the track's id, under names the playlist never asks for.
            {"track_id": tracks[paths[0]]["id"], "track_key": "renamed/once.flac"},
            {"track_id": tracks[paths[0]]["id"], "track_key": "renamed/twice.flac"},
            # By the track's key: another name of the second track.
            {"track_id": None, "track_key": tracks[paths[1]]["track_key"]},
            # By the requested path itself.
            {"track_id": None, "track_key": paths[2]},
            # A measured listen of the fifth track, named by the fourth track's path: counted only by its id.
            {"track_id": tracks[paths[4]]["id"], "track_key": paths[3], "measured": True},
            # Not scrobbled: never counted.
            {"track_id": tracks[paths[0]]["id"], "track_key": paths[0], "status": "pending"},
        ]
        for index, listen in enumerate(listens):
            measured = listen.get("measured")
            connection.execute(
                "insert into integration.listen_history (library_id, account_id, track_id, track_key, played_at, "
                "source_family, source_entry_id, scrobble_status, measurement_version, device_id, session_id, "
                "measured_listened_seconds, max_measured_contiguous_seconds, last_sequence, finalized) "
                "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (context["library_id"], context["account_id"], listen["track_id"], listen["track_key"],
                 played + timedelta(minutes=index),
                 "rendered_local_listen_session" if measured else "runtime_listen_history_adapter",
                 f"h10-{index}", listen.get("status", "scrobbled"),
                 "rendered-pcm-v1" if measured else None, uuid4() if measured else None,
                 uuid4() if measured else None, 60.0 if measured else None, 60.0 if measured else None,
                 1 if measured else None, True if measured else None),
            )
    actor = CurrentActor(
        state=ActorState.ACTIVE, account_id=context["account_id"], session_id=1, username_display="Playlist test",
        is_bootstrap_owner=True, current_library_id=context["library_id"],
        library_relationships=(LibraryRelationship(context["library_id"], "owner", True),),
    )
    live = SimpleNamespace(**vars(fixture), actor=actor)
    asgi_app = live_asgi_app(live, tmp_path, monkeypatch)
    titles = ["Listened by id", "Listened by key", "Listened by path", "Measured elsewhere"]
    asgi_app.state.library_state.update({
        "hydration_settled": True,
        "playlists": [{
            "playlist_id": "h10", "title": "Four tracks",
            # No track carries a scrobble count, so the detail reads them from listen history.
            "tracks": [{"path": path, "title": title, "artist": "Owner", "album": "Repair Album"}
                       for path, title in zip(paths, titles)],
        }],
    })
    return SimpleNamespace(fixture=live, app=asgi_app)


def _open_playlist(asgi_app) -> dict[str, int]:
    status, _headers, body = run_asgi_request(
        asgi_app, "GET", "/view-data", query={"surface": "playlists", "playlist_id": "h10"})
    assert status == 200, body
    rows = decode_json(body)["playlist_detail"]["track_rows"]
    return {row["title"]: row["track_stats"]["scrobble_count"] for row in rows}


def test_playlist_detail_reads_scrobble_counts_by_key_at_production_track_count(playlist_library, monkeypatch):
    entry = _checked_in_entries()[INTERACTION]
    measured: dict[int, OperationCounts] = {}

    def run(track_count: int) -> OperationCounts:
        add_filler_tracks(playlist_library.fixture, track_count)
        assert _open_playlist(playlist_library.app) == EXPECTED_COUNTS
        counts = OperationCounts()
        with counting_postgres(monkeypatch, counts):
            assert _open_playlist(playlist_library.app) == EXPECTED_COUNTS
        print(f"{track_count} tracks: {counts.scanned_rows} scanned rows, {counts.sql_statements} statements")
        measured[track_count] = counts
        return counts

    measure_scale_pair(
        interaction_id=INTERACTION,
        small=entry["cardinalities"]["small"],
        large=entry["cardinalities"]["production"],
        run=run,
        budgets=entry["budgets"],
        growth=(entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]),
    )
    for track_count, counts in measured.items():
        assert counts.scanned_rows <= PLAYLIST_SCANNED_ROWS, (
            f"opening a four-track playlist read {counts.scanned_rows} table rows at {track_count} tracks")
