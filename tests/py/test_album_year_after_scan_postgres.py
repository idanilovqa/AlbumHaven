"""Trial only, never merged: what an album keeps when a scan finds another year on one of its songs, for each way a scan
publishes, and what it has again once the song's year is put right. Made-up songs on real PostgreSQL."""
from __future__ import annotations

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _finish_live_reconciliation, watcher_repair_inventory,
)
from tests.py.test_scan_batch_writes_postgres import _entries

ALBUM = "Album 001"


def _state(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        albums = connection.execute(
            "select albums.id, albums.album_key, albums.release_year, albums.metadata->>'release_date' as release_date,"
            " (select max(rating) from app.album_ratings ratings where (ratings.library_id, ratings.album_key)"
            " = (albums.library_id, albums.album_key)) as rating,"
            " (select count(*) from library.local_tracks tracks where tracks.album_id = albums.id) as songs"
            " from library.local_albums albums where albums.title = %s order by albums.id", (ALBUM,)).fetchall()
        songs = connection.execute(
            "select files.private_path, files.track_id from library.local_track_files files"
            " where files.metadata #>> '{scan_cache,file_entry,album}' = %s", (ALBUM,)).fetchall()
        ratings = connection.execute("select count(*) as n from app.album_ratings where rating = 8").fetchone()["n"]
    return {"albums": [dict(row) for row in albums], "ratings": ratings,
            "songs": {row["private_path"]: row["track_id"] for row in songs}}


def _batch(fixture, entries, _changed):
    brought = {path: dict(entry) for path, entry in entries.items() if entry["album"] == ALBUM}
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries=brought, rebase_under_lock=lambda _latest: brought, caller="scan_batch")


def _full(fixture, entries, _changed, **options):
    fixture.adapter.save_snapshot({path: dict(entry) for path, entry in entries.items()}, "watcher-repair", 2.0,
                                  observed_library_root_ids={root["id"] for root in fixture.roots}, **options)


def _quick(fixture, entries, changed):
    _full(fixture, entries, changed, publish_paths={changed})


@pytest.mark.parametrize("scan", [_batch, _quick, _full], ids=["batch", "quick scan", "full scan"])
def test_live_an_album_with_one_other_year_keeps_its_row_rating_and_songs(
    watcher_repair_inventory, capsys, scan,  # noqa: F811
):
    fixture = watcher_repair_inventory
    entries = _entries(fixture, 4)
    fixture.seed(*entries.values())
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute(
            "insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)"
            " select owners.account_id, albums.library_id, albums.album_key, 8, 'explicit_import' from library.local_albums albums"
            " join app.bootstrap_owners owners on owners.owner_key = 'local-bootstrap-owner' where albums.title = %s"
            " on conflict (account_id, library_id, album_key) do update set rating = 8, provenance = 'explicit_import'",
            (ALBUM,)).rowcount == 1
        connection.commit()
    song = next(path for path, entry in entries.items() if entry["album"] == ALBUM and entry["track_number"] == 2)
    states = {}

    def look(name):
        state = states[name] = _state(fixture)
        with capsys.disabled():
            print(f"[album-year] {scan.__name__[1:]}, {name}: {state['albums']}, ratings {state['ratings']},"
                  f" songs the same {state['songs'] == states['before']['songs']}", flush=True)

    look("before")
    for name, year in (("one other year", 1999), ("the same scan again", 1999), ("put right", 2026)):
        if entries[song]["year"] != year:
            entries[song].update(year=year, mtime=entries[song]["mtime"] + 10)
        scan(fixture, entries, song)
        look(name)
        _finish_live_reconciliation(fixture.config)  # as the app does before it can publish the next scan

    before = states["before"]
    assert [album["release_year"] for album in before["albums"]] == [2026]
    for name, state in states.items():
        kept = [(album["id"], album["rating"], album["songs"]) for album in state["albums"]]
        assert kept == [(before["albums"][0]["id"], 8, 10)], name
        assert state["songs"] == before["songs"], name
    assert states["put right"]["albums"][0]["release_year"] == 2026
