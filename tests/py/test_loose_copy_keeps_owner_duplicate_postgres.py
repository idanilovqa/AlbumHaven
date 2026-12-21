"""A one-file copy of an album's song under another title, in a folder of loose copies, is a loose track; the
album it copies still marks that song as a duplicate in Album Details (real isolated Postgres).

The copy's file keeps its own album row, as every tagged file no built album represents does, so the copy link
(copy_folder_links' incomplete_copy_of) reaches it: the album's duplicate result loads it by key."""
from __future__ import annotations

from tests.e2e.support import isolatedPostgres
from tests.py.test_copy_folder_duplicates_postgres import DUPLICATE
from tests.py.test_copy_folder_links_live import SONGS, _album, _refresh
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

LONE = "Single track in a folder of unrelated tracks"
SECOND = (("Blue Window", 222), ("Red Roof", 248), ("Grey Stair", 201))
THIRD = (("Green Door", 187), ("White Gate", 276), ("Black Fence", 233))


def _seed(fixture):
    owners = [*_album(fixture, "Main Artist/1995 - Treasures Collection", "Treasures Collection"),
              *_album(fixture, "Main Artist/1995 - Second Album", "Second Album", songs=SECOND),
              *_album(fixture, "Main Artist/1995 - Third Album", "Third Album", songs=THIRD)]
    # A folder of loose copies: one song of each album, each under a title of its own.
    copies = [*_album(fixture, "Main Artist/Mixed", "Suites Only", songs=SONGS[1:2], numbers=[2]),
              *_album(fixture, "Main Artist/Mixed", "Other Thing", songs=SECOND[:1], numbers=[1]),
              *_album(fixture, "Main Artist/Mixed", "Third Thing", songs=THIRD[2:], numbers=[3])]
    fixture.seed(*owners, *copies)
    return copies


def test_live_the_copied_song_keeps_its_duplicate_mark_after_its_copy_becomes_a_loose_track(
        watcher_repair_inventory):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    copies = _seed(fixture)
    copy_path = copies[0]["path"]
    albums, folders = _refresh(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        labels = {row["private_path"]: row["label"] for row in connection.execute(
            """select private_path, metadata #>> '{scan_cache,file_entry,local_album_membership_problem}' as label
               from library.local_track_files where private_path = any(%s)""",
            ([entry["path"] for entry in copies],)).fetchall()}
        owner_key = connection.execute(
            "select album_key from library.local_albums where title = 'Treasures Collection'").fetchone()["album_key"]

    assert labels == {entry["path"]: LONE for entry in copies}, "each one-file copy is a loose track"
    assert folders["mixed"]["is_copy_container"], "a folder of loose copies"
    assert albums["Suites Only"]["copy_of"] == albums["Treasures Collection"]["id"], "linked to the album it copies"
    detail = PostgresLibraryBrowseRepository(fixture.config).build_album_detail_payload(owner_key)
    marked = {track["title"]: track for track in detail["tracks"] if track.get("is_problematic")}
    assert set(marked) == {"Harbor Lights"}, "only the copied song carries the Problematic Files icon"
    assert marked["Harbor Lights"]["problem_track_path"] == copy_path
    assert DUPLICATE in marked["Harbor Lights"]["problem_reasons"]
    assert detail["has_duplicate_files"] is True
    assert len(detail["tracks"]) == len(SONGS), "the loose copy adds no row to the album"


def test_live_the_loose_copy_is_listed_under_loose_tracks_and_never_as_an_album(watcher_repair_inventory):
    """Its album row stays, but no surface shows it as an album: the artist's gallery and search list only the
    albums, and Loose Tracks lists the copy."""
    import json

    from music_app.services import library_browse_postgres as browse, loose_track_store

    fixture = watcher_repair_inventory
    copies = _seed(fixture)
    _refresh(fixture)
    repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    gallery = repository.build_selected_artist_payload(query_params={"artist": "Main Artist", "surface": "albums"})
    cards = {candidate.get("name") for group in gallery.get("primary_artist_groups") or gallery.get("artist_groups")
             or [] for candidate in group.get("albums") or []}
    assert cards == {"Treasures Collection", "Second Album", "Third Album"}, "the artist's gallery shows no copy"
    for title in ("Suites Only", "Other Thing", "Third Thing"):
        found = repository.build_search_payload(query_params={"q": title, "surface": "albums"})
        assert title not in json.dumps(found.get("albums") or found.get("results") or [], default=str), (
            f"search shows no album {title}")
    loose_track_store.prepare(repository._inventory_repository, repository._owned_connection_context)
    loose = repository.build_library_loose_tracks_payload(query_params={})
    listed = json.dumps(loose.get("library_non_album_tracks") or [], default=str)
    assert all(json.dumps(entry["path"])[1:-1] in listed for entry in copies), "Loose Tracks lists every copy"


def test_live_the_loose_copy_is_never_sent_to_the_release_matcher(watcher_repair_inventory):
    """An album whose every live file is a loose track has no track the matcher compares, so the matcher leaves it
    out, as it leaves out an album whose files are gone."""
    from music_app.services.musicbrainz_release_identity_postgres import COMPARED_TRACK_SQL

    fixture = watcher_repair_inventory
    _seed(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        compared = {row["title"]: row["compared"] for row in connection.execute(
            "select albums.title, (select count(*) from library.local_tracks tracks"
            "  where tracks.library_id = albums.library_id and tracks.album_id = albums.id and " + COMPARED_TRACK_SQL
            + ") as compared from library.local_albums albums").fetchall()}
    assert compared == {"Treasures Collection": len(SONGS), "Second Album": 3, "Third Album": 3,
                        "Suites Only": 0, "Other Thing": 0, "Third Thing": 0}
