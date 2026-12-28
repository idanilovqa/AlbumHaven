"""After each kind of change the copy links and the folder classes are those a whole refresh finds (copy_folder_links):
renamed, renumbered, moved, missing, returned and deleted songs, files and albums, and each change undone."""
from __future__ import annotations

import psycopg

from music_app.services import copy_folder_links as links
from tests.e2e.support import isolatedPostgres
from tests.py.test_copy_folder_links_live import SONGS, _album, _refresh, _suites_case
from tests.py.test_copy_link_pairing_postgres import _LIBRARY_SQL
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _finish_live_reconciliation, watcher_repair_inventory)

_LINKS = """select title, metadata #>> '{incomplete_copy_of,album_key}' as copy_of, metadata ? 'stray_duplicate_of' as folded
    from library.local_albums order by title, album_key"""
_CLASSES = """select regexp_replace(folder_key, '^.*/', '') as folder, file_count, album_count, copy_file_count, is_copy_container
    from library.local_folder_copy_classes order by library_root_id, folder_key"""

# The missing state is computed from the scan's own mark (scan_cache_stale is a generated column).
_MISSING = """metadata = jsonb_set(files.metadata, '{scan_cache}', coalesce(files.metadata -> 'scan_cache', '{}') || '{"stale": true}')"""
_FOUND = "metadata = files.metadata #- '{scan_cache,stale}'"
_FILES = "update library.local_track_files files set {} from library.local_tracks tracks, library.local_albums albums"
_FILES += " where tracks.id = files.track_id and albums.id = tracks.album_id and albums.title = '{}'{}"
# One change after another, each a write a save, a scan, an undo or the user's own choice makes: what it is, its
# statement, and the albums linked after it that the change is about.
_CHANGES = (
    ("a source's song is renamed", """update library.local_tracks set title = 'Another Song' from library.local_albums albums
        where albums.id = album_id and albums.title = 'Treasures Collection' and track_number = 2""", {"Suites Only": False}),
    ("the rename is undone", """update library.local_tracks set title = 'Harbor Lights' from library.local_albums albums
        where albums.id = album_id and albums.title = 'Treasures Collection' and track_number = 2""", {"Suites Only": True}),
    ("the copy's album is renamed", "update library.local_albums set title = 'Suites Again' where title = 'Suites Only'",
     {"Suites Again": True}),
    ("a second source appears", """update library.local_tracks set track_number = track_number - 10 from library.local_albums albums
        where albums.id = album_id and albums.title = 'Box Set'""", {"Suites Again": False}),
    ("the second source's numbers change", """update library.local_tracks set track_number = track_number + 10 from library.local_albums albums
        where albums.id = album_id and albums.title = 'Box Set'""", {"Suites Again": True}),
    ("the second source is back", """update library.local_tracks set track_number = track_number - 10 from library.local_albums albums
        where albums.id = album_id and albums.title = 'Box Set'""", {"Suites Again": False}),
    ("the second source goes to another artist", """update library.local_albums set artist_id =
        (select id from library.local_artists where name = 'Alpha Band'), metadata = metadata || '{"album_artist": "Alpha Band"}'
        where title = 'Box Set'""", {"Suites Again": True}),
    ("and returns", """update library.local_albums set artist_id =
        (select id from library.local_artists where name = 'Score Writer'), metadata = metadata || '{"album_artist": "Score Writer"}'
        where title = 'Box Set'""", {"Suites Again": False}),
    ("the second source's year differs", "update library.local_albums set release_year = 1950 where title = 'Box Set'",
     {"Suites Again": True}),
    ("its year agrees again", "update library.local_albums set release_year = 2007 where title = 'Box Set'",
     {"Suites Again": False}),
    ("the second source is deleted", "delete from library.local_albums where title = 'Box Set'", {"Suites Again": True}),
    ("a source's file goes missing", _FILES.format(_MISSING, "Treasures Collection", " and tracks.track_number = 3"),
     {"Suites Again": False}),
    ("the file comes back", _FILES.format(_FOUND, "Treasures Collection", " and tracks.track_number = 3"),
     {"Suites Again": True}),
    ("a song moves to another album", """update library.local_tracks set album_id =
        (select id from library.local_albums where title = 'Shared Title' order by album_key limit 1), track_number = 9
        from library.local_albums albums where albums.id = album_id and albums.title = 'Treasures Collection' and track_number = 3""",
     {"Suites Again": False}),
    ("the move is undone", """update library.local_tracks set album_id =
        (select id from library.local_albums where title = 'Treasures Collection'), track_number = 3 where track_number = 9""",
     {"Suites Again": True}),
    ("a source's song has another length", """update library.local_tracks set duration_seconds = duration_seconds + 30
        from library.local_albums albums where albums.id = album_id and albums.title = 'Treasures Collection' and track_number = 2""",
     {"Suites Again": False}),
    ("its length is right again", """update library.local_tracks set duration_seconds = duration_seconds - 30
        from library.local_albums albums where albums.id = album_id and albums.title = 'Treasures Collection' and track_number = 2""",
     {"Suites Again": True}),
    ("a source's song is on another disc", """update library.local_tracks set disc_number = 2
        from library.local_albums albums where albums.id = album_id and albums.title = 'Treasures Collection' and track_number = 2""",
     {"Suites Again": False}),
    ("the disc is right again", """update library.local_tracks set disc_number = 1
        from library.local_albums albums where albums.id = album_id and albums.title = 'Treasures Collection' and track_number = 2""",
     {"Suites Again": True}),
    ("every source of a folder's other copies is renamed", """update library.local_tracks set title = local_tracks.title || ' (Live)'
        from library.local_albums albums where albums.id = album_id and albums.title = 'Alpha Songs'""", {"Suites Again": False}),
    ("and renamed back", """update library.local_tracks set title = replace(local_tracks.title, ' (Live)', '')
        from library.local_albums albums where albums.id = album_id and albums.title = 'Alpha Songs'""", {"Suites Again": True}),
    ("a folder's copies move to a folder of their own", _FILES.format(
        "private_path = replace(replace(files.private_path, 'Mixed\\', 'Apart\\'), 'Mixed/', 'Apart/')", "Alpha Extras", ""),
     {"Suites Again": False}),
    ("the files move back", _FILES.format(
        "private_path = replace(replace(files.private_path, 'Apart\\', 'Mixed\\'), 'Apart/', 'Mixed/')", "Alpha Extras", ""),
     {"Suites Again": True}),
    ("the artist's name changes", """update library.local_artists set name = 'Score Author' where name = 'Score Writer'""", {}),
    ("and back", """update library.local_artists set name = 'Score Writer' where name = 'Score Author'""", {"Suites Again": True}),
    ("a fuller album of one title gets the missing song", """update library.local_tracks set track_number = 4
        from library.local_albums albums where albums.id = album_id and albums.title = 'Shared Title' and track_number = 14""",
     {"Shared Title": True}),
    ("the fuller album is renamed", """update library.local_albums set title = 'Renamed Title' where id = (
        select album_id from library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id
        where albums.title = 'Shared Title' group by album_id order by count(*) desc limit 1)""", {"Shared Title": False}),
    ("and has its title again", "update library.local_albums set title = 'Shared Title' where title = 'Renamed Title'",
     {"Shared Title": True}),
    ("the source is deleted", "delete from library.local_albums where title = 'Treasures Collection'", {"Suites Again": False}),
)


def _state(connection):
    return [list(map(dict, connection.execute(read).fetchall())) for read in (_LINKS, _CLASSES)]


def _library_of_copies(fixture):
    seeded, seed = [], fixture.seed
    fixture.seed = lambda *entries: seeded.extend(entries)
    _suites_case(fixture)
    fixture.seed = seed
    # One seed: each is the whole library's snapshot.
    fixture.seed(
        *seeded,
        *_album(fixture, "Box", "Box Set", artist="Score Writer", year=2007, songs=SONGS[:3], numbers=[11, 12, 13]),
        *_album(fixture, "Whole", "Shared Title", numbers=[1, 2, 3, 14, 5, 6]),
        *_album(fixture, "Part", "Shared Title", artist="Other Name", songs=(SONGS[1], SONGS[3], SONGS[4]), numbers=[2, 4, 5]),
    )
    albums, _folders = _refresh(fixture)
    assert albums["Suites Only"]["copy_of"] == albums["Treasures Collection"]["id"]


def test_live_each_change_leaves_the_links_and_classes_a_whole_refresh_finds(watcher_repair_inventory):  # noqa: F811
    """Through the change's own triggers and the replay of its marks. After a difference the library is refreshed, so
    each change is judged alone, and all are named."""
    fixture = watcher_repair_inventory
    _library_of_copies(fixture)
    wrong = []
    for change, statement, expected in _CHANGES:
        try:
            with isolatedPostgres._connect(fixture.setup_url) as connection:
                assert connection.execute(statement).rowcount > 0, "it changed no row"
        except (AssertionError, psycopg.Error) as error:
            wrong.append((change, "not made", type(error).__name__, str(error)))
            continue
        _finish_live_reconciliation(fixture.config)
        with isolatedPostgres._connect(fixture.runtime_url) as connection:
            found = _state(connection)
            links.refresh_all_copy_folders_and_links(connection, connection.execute(_LIBRARY_SQL).fetchone()["id"])
            fresh = _state(connection)
        for part, replayed, rebuilt in zip(("links", "folders"), found, fresh):
            if replayed != rebuilt:
                wrong.append((change, part, [row for row in replayed if row not in rebuilt], [row for row in rebuilt if row not in replayed]))
        for title, linked in expected.items():
            if any(row["copy_of"] for row in fresh[0] if row["title"] == title) is not linked:
                wrong.append((change, "expected", title, linked, fresh))
    assert not wrong, "\n".join(map(str, wrong))
