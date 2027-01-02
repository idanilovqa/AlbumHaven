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
        return {row["artist_display"] for row in connection.execute(
            "select artist_display from library.gallery_membership_entries where album_key = %s",
            (album_key,)).fetchall()}


def _albums_of(fixture):
    """Each band's page: its albums, as the artist page reads them."""
    from music_app.services.library_browse_postgres import _selected_artist_sql

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        keys = [row["artist_key"] for row in connection.execute("select artist_key from library.local_artists").fetchall()]
        found = {}
        for row in connection.execute(_selected_artist_sql(), {
                "artist_keys": keys, "category_count": 0, "visible_categories": []}).fetchall():
            found.setdefault(row["artist_name"], set()).add(row["album_title"])
        return found


def _counts(fixture):
    """Each band's album count in the gallery's artist list."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {row["artist_name"]: row["occurrence_count"] for row in connection.execute(
            "select distinct artist_name, occurrence_count from library.gallery_membership_artists").fetchall()}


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


def test_filing_leaves_one_owner_in_place_and_keeps_every_one_the_tags_gave(filed):
    fixture, _entries, _album = filed
    owners = """select credits.id, artists.name, credits.metadata from library.local_album_featured_artists credits
        join library.local_artists artists on artists.id = credits.artist_id
        join library.local_albums albums on albums.id = credits.album_id
        where albums.title = 'Paper Boats' and credits.featured_kind = 'owner' order by credits.id"""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind)
            select albums.library_id, albums.id, artists.id, 'owner' from library.local_albums albums
            join library.local_artists artists on artists.library_id = albums.library_id
            where albums.title = 'Paper Boats' and artists.name = 'Harbourline'""")
        before = connection.execute(owners).fetchall()
    assert [row["name"] for row in before] == ["Rowan Vale", "Harbourline"]
    _file(fixture, "Paper Boats", "Third Tide")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        [after] = connection.execute(owners).fetchall()
    assert after["name"] == "Third Tide" and after["id"] in {row["id"] for row in before}
    assert {kept["name"] for kept in after["metadata"]["filed_by_choice"]} == {"Rowan Vale", "Harbourline"}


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


@pytest.mark.parametrize("artist,merged", [("Third Tide", False), ("Harbourline", False), ("Third Tide", True)],
                         ids=["another band", "the same band", "joining an album that band has"])
def test_a_tag_save_of_the_album_artist_wins_over_the_saved_release(filed, artist, merged):
    fixture, entries, album = filed
    if merged:
        held = fixture.entry("Filed/Three/3.flac", artist=artist, album="Copper Lantern")
        fixture.adapter.persist_targeted_inventory_mutation(
            root_id=fixture.roots[0]["id"], active_file_entries={held["path"]: {**held, "album_artist": artist}})
    fixture.adapter.persist_structural_tag_edit(
        changed_paths={entry["path"] for entry in entries},
        previous_file_entries={entry["path"]: entry for entry in entries},
        updated_file_entries={entry["path"]: {**entry, "album_artist": artist} for entry in entries},
        changed_field_names={"album_artist"}, rebuild_relation_projection=True)
    ready(fixture)
    assert _owners(fixture, "Copper Lantern") == {artist}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        # Of albums that hold a song: a row kept without songs for those that joined another album is in no
        # list and is matched to nothing, and keeps what it held for when they return.
        assert connection.execute(
            "select count(*) as n from library.local_album_featured_artists credits"
            " where credits.metadata ? 'filed_by_choice' and exists ("
            "select 1 from library.local_tracks songs where songs.album_id = credits.album_id)"
        ).fetchone()["n"] == 0
    assert _albums_of(fixture)[artist] == {"Copper Lantern"}


def test_only_the_moved_album_leaves_the_old_bands_page_and_count(filed):
    fixture, _entries, album = filed
    assert _albums_of(fixture) == {"Harbourline": {"Copper Lantern"}, "Rowan Vale": {"Paper Boats"}}
    assert _counts(fixture) == {"Harbourline": 1, "Rowan Vale": 1}
    with isolatedPostgres._connect(fixture.setup_url) as connection, connection.transaction():
        unfile_album(connection, album["library_id"], album["album_key"])
    ready(fixture)
    assert _albums_of(fixture) == {"Rowan Vale": {"Copper Lantern", "Paper Boats"}}
    assert _counts(fixture) == {"Rowan Vale": 2}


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
