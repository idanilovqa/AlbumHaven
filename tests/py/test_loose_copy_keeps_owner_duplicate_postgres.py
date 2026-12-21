"""A one-file copy of an album's song under another title, in a folder of unrelated tracks, is a loose track;
the album it copies still marks that song as a duplicate in Album Details (real isolated Postgres)."""
from __future__ import annotations

from tests.e2e.support import isolatedPostgres
from tests.py.test_copy_folder_links_live import SONGS, _album, _refresh
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

LONE = "Single track in a folder of unrelated tracks"


def _seed(fixture):
    owner = _album(fixture, "Main Artist/1995 - Treasures Collection", "Treasures Collection")
    copy = _album(fixture, "Main Artist/Mixed", "Suites Only", songs=SONGS[1:2], numbers=[2])
    others = [*_album(fixture, "Main Artist/Mixed", "Other Thing", artist="Second Artist",
                      songs=(("Blue Window", 222),), numbers=[7]),
              *_album(fixture, "Main Artist/Mixed", "Third Thing", artist="Third Artist",
                      songs=(("Green Door", 187),), numbers=[4])]
    fixture.seed(*owner, *copy, *others)
    return copy[0]["path"]


def test_live_the_copied_song_keeps_its_duplicate_mark_after_its_copy_becomes_a_loose_track(
        watcher_repair_inventory):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    copy_path = _seed(fixture)
    albums, _folders = _refresh(fixture)
    from music_app.services.loose_copy_owners import refresh_loose_copy_owners

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        library_id = connection.execute("select id from library.libraries order by id limit 1").fetchone()["id"]
        owners = refresh_loose_copy_owners(connection, library_id, paths=[copy_path])
        connection.commit()
        label = connection.execute(
            """select metadata #>> '{scan_cache,file_entry,local_album_membership_problem}' as label
               from library.local_track_files where private_path = %s""", (copy_path,)).fetchone()["label"]
        owner_key = connection.execute(
            "select album_key from library.local_albums where title = 'Treasures Collection'").fetchone()["album_key"]

    assert label == LONE and "Suites Only" not in albums, "the one-file copy is a loose track, not an album"
    assert owners == {albums["Treasures Collection"]["id"]}, "the copy names the one album it copies"
    relinked, _folders = _refresh(fixture)
    assert {title: (row["copy_of"], row["stray_of"]) for title, row in relinked.items()} == {
        title: (row["copy_of"], row["stray_of"]) for title, row in albums.items()}, (
        "the assigned copy changes no album's own copy links")
    detail = PostgresLibraryBrowseRepository(fixture.config).build_album_detail_payload(owner_key)
    marked = {track["title"]: track for track in detail["tracks"] if track.get("is_problematic")}
    assert set(marked) == {"Harbor Lights"}, "only the copied song carries the Problematic Files icon"
    assert marked["Harbor Lights"]["problem_track_path"] == copy_path
    assert len(detail["tracks"]) == len(SONGS), "the loose copy adds no row to the album"
