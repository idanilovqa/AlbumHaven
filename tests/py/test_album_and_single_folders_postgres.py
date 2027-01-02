"""An album folder and a single folder of the same title are two albums (real isolated Postgres).

The artist folder holds "Альбомы/1994 - Тропа в небо (2017, North Press)", sixteen songs whose album artist tag
is a wrong "VA" with the band as track artist, and "Синглы, EPs/1994 - Тропа в небо (1994, Old Press)", the
four-song single tagged with the band as album artist: three of the album's songs, the title song again in another
version. Same title, same year. They are two releases: the single becomes its own album, which the duplicate
check then shows on the album, never one twenty-song tracklist; the folded "VA" never moves either folder's files
to the other's album.
"""
from __future__ import annotations

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

BAND = "Синий Ключ"
TITLE = "Тропа в небо"
ALBUM = f"{BAND}/Альбомы/1994 - {TITLE} (2017, North Press)"
SINGLE = f"{BAND}/Синглы, EPs/1994 - {TITLE} (1994, Old Press)"
ALBUM_SONGS = [(TITLE, 185), ("Песочный дом", 217), ("Ночной трамвай", 201), ("Любите, друзья", 167),
               *((f"Песня {number}", 150 + number) for number in range(5, 17))]
SINGLE_SONGS = [(TITLE, 185), ("Песочный дом", 217), ("Любите, друзья", 167), (TITLE, 229)]


def _seed(fixture):
    entries = []
    for folder, songs, album_artist in ((ALBUM, ALBUM_SONGS, "VA"), (SINGLE, SINGLE_SONGS, BAND)):
        for number, (song, seconds) in enumerate(songs, start=1):
            entry = fixture.entry(f"{folder}/{number:02d}. {song}.mp3", album=TITLE, artist=BAND)
            entry.update(album_artist=album_artist, title=song, track_number=number, duration_seconds=seconds,
                         year=1994)
            entries.append(entry)
    fixture.seed(*entries)


def test_live_an_album_folder_and_a_single_folder_of_one_title_are_two_albums(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    _seed(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        rows = connection.execute(
            """select files.private_path, albums.id, albums.album_key
               from library.local_track_files files
               join library.local_tracks tracks on tracks.id = files.track_id
               left join library.local_albums albums on albums.id = tracks.album_id""").fetchall()
    by_folder: dict[str, set[tuple[object, object]]] = {}
    for row in rows:
        folder = "album" if "/Альбомы/" in row["private_path"].replace("\\", "/") else "single"
        by_folder.setdefault(folder, set()).add((row["id"], row["album_key"]))
    print("ALBUMS", by_folder)

    assert len(by_folder["album"]) == 1 and len(by_folder["single"]) == 1, "each folder is one album"
    assert by_folder["album"] != by_folder["single"], "the album and the single are two albums"
    assert None not in {album_id for album_id, _key in by_folder["album"] | by_folder["single"]}
