"""FTC-NON-ALBUM-013 in real Postgres: a cleared-Album track stays in its album only, also after a full rescan.

An Edit Tags save clears the Album of one numbered track; its siblings still name the album, so the track stays
in that album. Owner ruling (2026-12-05, INT-039, "Album only"; migration 0352): it is not listed in the
artist's Loose Tracks, and Problematic Files still flags it ("Missing album"). A full rescan of the same files
keeps both.
"""
from __future__ import annotations

import pytest

from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_problematic_albums import _ready_problematic_index

ARTIST = "E2E Rarity Artist"
ALBUM = "Queued Album Rename Fixture"
BLANK = "02 - Rename Track 2.flac"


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
    fixture.index_ready = lambda: _ready_problematic_index(fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"])
    fixture.index_ready()
    return fixture


def _artist_loose_tracks(fixture):
    payload = fixture.repository.build_library_loose_tracks_payload(query_params={"artist": ARTIST})
    return [(track["path"], track.get("is_problematic"), track.get("problem_reasons"))
            for track in [*payload.get("library_non_album_tracks", ()), *payload.get("non_album_tracks", ())]]


def _problem_reasons_of(fixture, track_path):
    """The Problematic Files reasons listed for one track (the album detail Album Details opens)."""
    detail = fixture.repository.build_problematic_album_payload_by_track_paths({track_path}) or {}
    tracks = [track for track in detail.get("tracks") or () if str(track.get("path") or "") == track_path]
    assert tracks, "the album detail lists the track"
    return [*(tracks[0].get("problem_reasons") or ()), *(detail.get("problem_reasons") or ())]


def test_live_a_cleared_album_track_stays_in_its_album_only_and_keeps_its_problem_flag_after_a_full_rescan(album):
    from music_app.services.cache import persist_structural_tag_edit_for_config

    assert _artist_loose_tracks(album) == []
    tagged = {entry["path"]: dict(entry) for entry in album.entries}
    cleared = {**tagged, album.blank: {**tagged[album.blank], "album": ""}}
    persist_structural_tag_edit_for_config(
        album.repository._config, changed_paths={album.blank}, previous_file_entries=tagged,
        updated_file_entries=cleared, changed_field_names={"album"},
        blank_album_evidence=lambda _paths: {path: entry for path, entry in cleared.items() if path != album.blank})
    album.index_ready()
    assert _artist_loose_tracks(album) == []
    assert "Missing album" in _problem_reasons_of(album, album.blank)

    album.seed(*cleared.values())  # a full rescan of the same files
    album.index_ready()
    assert _artist_loose_tracks(album) == []
    assert "Missing album" in _problem_reasons_of(album, album.blank)
