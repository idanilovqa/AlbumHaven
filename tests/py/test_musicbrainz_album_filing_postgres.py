"""An album a saved release files under its band stays there, listed once, whatever publishes it next."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_album_filing import file_album, unfile_album
from tests.e2e.support import isolatedPostgres
from tests.py.test_album_owner_publication_postgres import album_state, ready, republish_loaded_snapshot
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_musicbrainz_album_info import BAND


def _file(fixture, title, name="Harbourline"):
    with isolatedPostgres._connect(fixture.setup_url) as connection, connection.transaction():
        album = connection.execute("select id as album_id, library_id, album_key from library.local_albums"
                                   " where title = %s", (title,)).fetchone()
        file_album(connection, album, BAND, name, another_band=True)
        return album


def _owners(fixture, title):
    return {name for name, kind in album_state(fixture, title)[1] if kind == "owner"}


def _gallery_artists(fixture, album_key):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {row["name"] for row in connection.execute(
            "select artists.name from library.gallery_membership_entries entries"
            " join library.local_artists artists on artists.id = entries.artist_id where entries.album_key = %s",
            (album_key,)).fetchall()}


@pytest.fixture
def filed(watcher_repair_inventory):  # noqa: F811
    fixture = watcher_repair_inventory
    entries = [fixture.entry(f"Filed/One/{n}.flac", artist="Rowan Vale", album="Copper Lantern") for n in (1, 2)]
    sibling = fixture.entry("Filed/Two/1.flac", artist="Rowan Vale", album="Paper Boats")
    for entry in (*entries, sibling):
        entry["album_artist"] = "Rowan Vale"
    fixture.seed(*entries, sibling)
    ready(fixture)
    album = _file(fixture, "Copper Lantern")
    ready(fixture)
    assert (_owners(fixture, "Copper Lantern"), _owners(fixture, "Paper Boats")) == ({"Harbourline"}, {"Rowan Vale"})
    return fixture, entries, album


def test_a_full_scan_and_a_watcher_update_leave_it_there(filed):
    fixture, entries, album = filed
    republish_loaded_snapshot(fixture)
    assert _owners(fixture, "Copper Lantern") == {"Harbourline"}
    assert _gallery_artists(fixture, album["album_key"]) == {"Harbourline"}, "the gallery lists it once"
    updated = {**entries[0], "title": "Winter Harbour"}
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id=fixture.roots[0]["id"], active_file_entries={updated["path"]: updated})
    ready(fixture)
    assert _owners(fixture, "Copper Lantern") == {"Harbourline"}
    assert _owners(fixture, "Paper Boats") == {"Rowan Vale"}


def test_a_tag_save_that_renames_the_album_leaves_it_there(filed):
    fixture, entries, album = filed
    fixture.adapter.persist_structural_tag_edit(
        changed_paths={entry["path"] for entry in entries},
        previous_file_entries={entry["path"]: entry for entry in entries},
        updated_file_entries={entry["path"]: {**entry, "album": "Glass Meadow"} for entry in entries},
        changed_field_names={"album"}, rebuild_relation_projection=True)
    assert _owners(fixture, "Glass Meadow") == {"Harbourline"}


def test_tracks_split_off_it_go_to_the_band_their_tags_name(filed):
    fixture, entries, _album = filed
    moved = entries[0]
    fixture.adapter.persist_structural_tag_edit(
        changed_paths={moved["path"]}, previous_file_entries={moved["path"]: moved},
        updated_file_entries={moved["path"]: {**moved, "album": "Glass Meadow"}},
        changed_field_names={"album"}, rebuild_relation_projection=True)
    assert _owners(fixture, "Glass Meadow") == {"Rowan Vale"}
    assert _owners(fixture, "Copper Lantern") == {"Harbourline"}


def test_tracks_merged_into_another_album_do_not_take_that_album_along(filed):
    fixture, entries, _album = filed
    fixture.adapter.persist_structural_tag_edit(
        changed_paths={entry["path"] for entry in entries},
        previous_file_entries={entry["path"]: entry for entry in entries},
        updated_file_entries={entry["path"]: {**entry, "album": "Paper Boats"} for entry in entries},
        changed_field_names={"album"}, rebuild_relation_projection=True)
    assert _owners(fixture, "Paper Boats") == {"Rowan Vale"}


def test_the_way_back_survives_a_publication(filed):
    fixture, _entries, album = filed
    republish_loaded_snapshot(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection, connection.transaction():
        unfile_album(connection, album["library_id"], album["album_key"])
    republish_loaded_snapshot(fixture)
    assert _owners(fixture, "Copper Lantern") == {"Rowan Vale"}


def test_searching_the_band_finds_the_album_under_that_band(filed):
    from music_app.services.library_browse_postgres import _search_preview_sql

    fixture, _entries, album = filed

    def found(query):
        params = {"query_like": f"%{query}%", "query_latin_like": None, "category_count": 0, "visible_categories": [],
                  "include_missing": True, "search_artist_keys": []}
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            return {(row["album_key"], row["artist_name"])
                    for row in connection.execute(_search_preview_sql(), params).fetchall()}

    assert found("Harbourline") == {(album["album_key"], "Harbourline")}
    assert {artist for key, artist in found("Copper Lantern") if key == album["album_key"]} == {"Harbourline"}
