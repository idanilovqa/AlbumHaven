"""FTC-NON-ALBUM-013 in real Postgres: the Loose Tracks read keeps a cleared-Album track's "!" after a full rescan.

An Edit Tags save clears the Album of one numbered track; its siblings still name the album, so the track stays
in that album and is also listed in the artist's Loose Tracks, where Problematic Files flags it ("Missing
album"). A full rescan of the same files keeps both. The page's own copies of the list must carry this read's
flag (modal-and-overlay-helpers.readMissingLooseTrackProblemFlags); this proves the read itself still gives it.
"""
from __future__ import annotations

import time

import psycopg
import pytest

from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_problematic_albums import _ready_problematic_index

ARTIST = "E2E Rarity Artist"
ALBUM = "Queued Album Rename Fixture"
BLANK = "02 - Rename Track 2.flac"


def _every_change_evaluated(database_url):
    """The index answers while another pass still evaluates a save's change, with the reasons from before it."""
    deadline = time.monotonic() + 30
    with psycopg.connect(database_url, autocommit=True) as connection:
        while True:
            _ready_problematic_index(database_url)
            if not connection.execute(
                    "select exists(select 1 from library.problematic_index_dirty_albums)").fetchone()[0]:
                return
            assert time.monotonic() < deadline, "The change was never evaluated."
            time.sleep(0.05)


@pytest.fixture
def album(watcher_repair_inventory):
    from music_app.services import library_browse_postgres as browse, loose_track_store

    fixture = watcher_repair_inventory
    fixture.entries = []
    for number in range(1, 19):
        name = f"{number:02d} - Rename Track {number}.flac"
        entry = fixture.entry(f"{ARTIST}/{ALBUM}/{name}", artist=ARTIST, album=ALBUM)
        entry.update(album_artist=ARTIST, title=f"Rename Track {number}", track_number=number, year=2026)
        fixture.entries.append(entry)
    fixture.blank = next(entry["path"] for entry in fixture.entries if entry["path"].endswith(BLANK))
    fixture.seed(*fixture.entries)
    # The pooled repository, as the app runs it: Problematic Files says which listed track carries the "!".
    fixture.repository = browse.PostgresLibraryBrowseRepository(
        {**fixture.config, "ALBUM_HAVEN_PROBLEMATIC_INDEX_ENABLED": "1"})
    loose_track_store.prepare(fixture.repository._inventory_repository, fixture.repository._owned_connection_context)
    fixture.index_ready = lambda: _every_change_evaluated(fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"])
    fixture.index_ready()
    return fixture


def _artist_loose_tracks(fixture):
    payload = fixture.repository.build_library_loose_tracks_payload(query_params={"artist": ARTIST})
    return [(track["path"], track.get("is_problematic"), track.get("problem_reasons"))
            for track in [*payload.get("library_non_album_tracks", ()), *payload.get("non_album_tracks", ())]]


def test_live_a_cleared_album_track_keeps_its_problem_flag_in_loose_tracks_after_a_full_rescan(album):
    from music_app.services.cache import persist_structural_tag_edit_for_config

    assert _artist_loose_tracks(album) == []
    tagged = {entry["path"]: dict(entry) for entry in album.entries}
    cleared = {**tagged, album.blank: {**tagged[album.blank], "album": ""}}
    persist_structural_tag_edit_for_config(
        album.repository._config, changed_paths={album.blank}, previous_file_entries=tagged,
        updated_file_entries=cleared, changed_field_names={"album"},
        blank_album_evidence=lambda _paths: {path: entry for path, entry in cleared.items() if path != album.blank})
    album.index_ready()
    [(path, problematic, reasons)] = _artist_loose_tracks(album)
    assert (path, problematic) == (album.blank, True) and "Missing album" in reasons

    album.seed(*cleared.values())  # a full rescan of the same files
    album.index_ready()
    [(path, problematic, reasons)] = _artist_loose_tracks(album)
    assert (path, problematic) == (album.blank, True) and "Missing album" in reasons
