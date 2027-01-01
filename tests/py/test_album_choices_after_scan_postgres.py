"""Trial only, never merged: what the user chose for an album (its cover, its second artwork and that one's order, its
MusicBrainz artist and release, its rating) when a scan finds another year on one of its songs, and when that year is put
right. Asked of what Album Details reads, for the orders in which the app's scans publish. Made-up songs, real PostgreSQL."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from music_app.services.album_additional_artworks_postgres import AlbumAdditionalArtworkRepository
from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _finish_live_reconciliation, watcher_repair_inventory,
)
from tests.py.test_moved_album_cover_path_postgres import _choose_as_an_ordered_save_recorded_it
from tests.py.test_scan_batch_writes_postgres import _entries
from tests.py.test_shared_folder_cover_choice_postgres import _jpeg, _sha

ALBUM = "Album 001"
MUSICBRAINZ_ARTIST = "00000000-0000-4000-8000-000000000001"


def _rows(fixture, query, parameters=()):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return [dict(row) for row in connection.execute(query, parameters).fetchall()]


def _batch(fixture, entries):
    brought = {path: dict(entry) for path, entry in entries.items() if entry["album"] == ALBUM}
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries=brought, rebase_under_lock=lambda _latest: brought, caller="scan_batch")
    _finish_live_reconciliation(fixture.config)


def _whole(fixture, entries):
    fixture.adapter.save_snapshot({path: dict(entry) for path, entry in entries.items()}, "watcher-repair", 2.0,
                                  observed_library_root_ids={root["id"] for root in fixture.roots})
    _finish_live_reconciliation(fixture.config)


# A Full Rescan's batches come before its whole publication; a quick scan publishes in batches alone; a scan whose
# batches were left out (a queued change of the folders) publishes the whole library without them.
SCANS = {"full rescan": (_batch, _whole), "quick scan": (_batch,), "whole library without batches": (_whole,)}


def _choose(fixture, folder):
    """Every choice a user can make for the album, as the app's own saves leave it."""
    for name, art in (("cover.jpg", "newer"), ("chosen.jpg", "chosen"), ("back.jpg", "other")):
        (folder / name).write_bytes(_jpeg(art, 600))
    album, = _rows(fixture, "select id, library_id, album_key from library.local_albums where title = %s", (ALBUM,))
    _choose_as_an_ordered_save_recorded_it(fixture, album, folder / "chosen.jpg", _sha(_jpeg("chosen", 600)))
    AlbumAdditionalArtworkRepository(fixture.config, connect=isolatedPostgres._connect).save(
        album_id=album["id"], slot=1, account_id=None, covers=[
            {"source_kind": "remote", "cover_path": None, "remote_url": "https://img.example/b.jpg"},
            {"source_kind": "local", "cover_path": str(folder / "back.jpg"), "remote_url": None},
            {"source_kind": "remote", "cover_path": None, "remote_url": "https://img.example/a.jpg"}])
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            "insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)"
            " select account_id, %(library_id)s, %(album_key)s, 8, 'explicit_import' from app.bootstrap_owners"
            " where owner_key = 'local-bootstrap-owner' on conflict (account_id, library_id, album_key)"
            " do update set rating = 8, provenance = 'explicit_import'", album)
        connection.execute("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
                           " values (%s, 'Artist 00', now())", (MUSICBRAINZ_ARTIST,))
        connection.execute(
            "insert into library.local_album_artist_identities"
            " (library_id, album_key, artist_mbid, decision_source, matcher_version) values (%s, %s, %s, 'manual', 4)",
            (album["library_id"], album["album_key"], MUSICBRAINZ_ARTIST))
        connection.execute(
            "insert into library.local_mbid_assertions"
            " (library_id, album_id, target_kind, target_key, evidence_source, mbid_assertion_state)"
            " values (%(library_id)s, %(id)s, 'album', %(album_key)s, 'owner', 'asserted')", album)
        connection.commit()


def _on_screen(fixture, song):
    """The album that holds the song, as Album Details reads it."""
    album, = _rows(fixture, "select albums.id, albums.album_key from library.local_track_files files"
                            " join library.local_tracks tracks on tracks.id = files.track_id"
                            " join library.local_albums albums on albums.id = tracks.album_id"
                            " where files.private_path = %s", (song,))
    shown = PostgresLibraryBrowseRepository(fixture.config).build_album_detail_payload(album["album_key"])
    artworks = AlbumAdditionalArtworkRepository(fixture.config, connect=isolatedPostgres._connect)
    return {
        "row": album["id"], "key": album["album_key"], "year": shown.get("year"),
        "choices": {
            "cover": Path(str(shown.get("cover_path") or "none")).name,
            "chosen by": shown.get("cover_selection_origin"),
            "second artwork": [Path(one.get("cover_path") or one["remote_cover_url"]).name
                               for one in artworks.list_for_album(album_id=album["id"])],
            "rating": (shown.get("album_preference") or {}).get("rating"),
            "MusicBrainz artist": json.dumps(shown.get("musicbrainz_artist"), sort_keys=True, default=str),
            "MusicBrainz release": len(_rows(
                fixture, "select id from library.local_mbid_assertions where album_id = %s", (album["id"],))),
            "songs": len(shown.get("tracks") or ()),
        },
    }


@pytest.mark.parametrize("scan", sorted(SCANS))
def test_live_an_albums_choices_stay_on_screen_when_one_songs_year_changes(
    watcher_repair_inventory, capsys, scan,  # noqa: F811
):
    fixture = watcher_repair_inventory
    fixture.config["IMAGE_EXTENSIONS"] = {".jpg"}
    entries = _entries(fixture, 4)
    fixture.seed(*entries.values())
    song = next(path for path, entry in entries.items() if entry["album"] == ALBUM and entry["track_number"] == 2)
    _choose(fixture, Path(song).parent)
    steps, left = {}, {}

    def look(name):
        steps[name] = _on_screen(fixture, song)
        left[name] = _rows(
            fixture, "select albums.id, albums.album_key from library.local_albums albums"
                     " where albums.title = %s and albums.id <> %s order by 1", (ALBUM, steps[name]["row"]))
        with capsys.disabled():
            print(f"[album-choices] {scan}, {name}: {steps[name]}; other rows of the album: {left[name]}", flush=True)

    look("before")
    before = steps["before"]["choices"]
    assert (before["cover"], before["chosen by"], before["rating"], before["MusicBrainz release"], before["songs"]) == (
        "chosen.jpg", "user", 8, 1, 10)
    assert before["second artwork"] == ["b.jpg", "back.jpg", "a.jpg"] and MUSICBRAINZ_ARTIST in before["MusicBrainz artist"]
    for name, year in (("one other year", 1999), ("put right", 2026)):
        entries[song].update(year=year, mtime=entries[song]["mtime"] + 10)
        for publish in SCANS[scan]:
            publish(fixture, entries)
            look(f"{name}, after {publish.__name__[1:]}")

    lost = {name: {what: (before[what], now) for what, now in step["choices"].items() if now != before[what]}
            for name, step in steps.items() if step["choices"] != before}
    assert lost == {}
    assert {name: rows for name, rows in left.items() if rows} == {}, "an emptied row was left behind"
