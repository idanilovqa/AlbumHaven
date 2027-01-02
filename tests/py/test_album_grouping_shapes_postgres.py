"""How a full scan groups five folder shapes into albums (real isolated Postgres).

- One album folder whose files spell the title two ways (a one-letter typo on two files) is one album.
- "CD1" and "CD2" folders whose album tags end in "(CD1)" and "(CD2)" are one album without the marker.
- A box folder of "CD1"…"CD6" folders, each pair tagged as its own concert title and credit, is one box album.
- A folder of one-file albums by unrelated artists, beside copies of other albums' songs, holds loose tracks.
- Two edition folders of one album folder are two albums, each with its own tracks.
"""
from __future__ import annotations

import json
from pathlib import Path

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

LONE = "Single track in a folder of unrelated tracks"
DUPLICATE = "Duplicate track outside album folder"


def _add(fixture, entries, path, *, album, album_artist, title, number, disc=None, year=1993, seconds=200,
         edition=""):
    entry = fixture.entry(path, album=album, artist=album_artist)
    entry.update(album_artist=album_artist, title=title, track_number=number, disc_number=disc, year=year,
                 duration_seconds=seconds, edition=edition)
    entries.append(entry)
    return entry


def _albums_by_folder(fixture):
    """Each file's folder (below the artist folder) with its album id, key and title."""
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        rows = connection.execute(
            """select files.private_path, albums.id, albums.album_key, albums.title,
                      files.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}' as label
               from library.local_track_files files
               join library.local_tracks tracks on tracks.id = files.track_id
               left join library.local_albums albums on albums.id = tracks.album_id""").fetchall()
    print("ROWS", [(row["private_path"].replace("\\", "/").split("/repair-main/")[-1][-70:], row["id"],
                    row["album_key"], row["label"]) for row in rows])
    return rows


def test_live_a_one_letter_title_typo_on_two_files_joins_its_album(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    entries = []
    folder = "Singer One/complete/Singer One - 1993 - Poetry Gospel"
    for number in range(1, 13):
        _add(fixture, entries, f"{folder}/{number:02d}. Song {number}.mp3", album_artist="Singer One",
             album="Poentry Gospel" if number <= 2 else "Poetry Gospel", title=f"Song {number}", number=number)
    fixture.seed(*entries)
    rows = _albums_by_folder(fixture)
    assert {(row["album_key"], row["title"]) for row in rows} == {("singer one::poetry gospel", "Poetry Gospel")}
    assert len(rows) == 12


def test_live_cd_image_folders_whose_titles_end_in_their_cd_marker_are_one_album_of_their_sheets_tracks(
        watcher_repair_inventory, monkeypatch):
    """Each CD folder holds one FLAC image, tagged as the album's track 2 and "(CD1)" or "(CD2)", and a CUE sheet
    of that disc's scenes. They are one album without the marker, each disc's tracks the sheet's."""
    from tests.py.test_cue_scan_publication_live import _publish_scan
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    artist = "Radio Orchestra, Conductor"
    scenes = {1: [f"Scene {number}" for number in range(1, 11)], 2: [f"Scene {number}" for number in range(11, 17)]}
    images = []
    for disc, titles in scenes.items():
        image = fixture.entry(f"{artist}/1892 - Ballet/CD{disc}/image.flac", album=f"Composer: The Ballet (CD{disc})",
                              artist=artist)
        image.update(album_artist=artist, title=f"Scene - Disc {disc} image", track_number=2, disc_number=None,
                     year=1892, duration_seconds=2668)
        Path(image["path"]).with_name("image.cue").write_text(
            f'PERFORMER "{artist}"\nTITLE "Composer: The Ballet (CD{disc})"\nFILE "image.flac" WAVE\n' + "".join(
                f'  TRACK {index:02d} AUDIO\n    TITLE "{title}"\n    INDEX 01 {(index - 1) * 2:02d}:00:00\n'
                for index, title in enumerate(titles, start=1)), encoding="utf-8")
        images.append(image)
    _publish_scan(fixture, images, monkeypatch)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        albums = connection.execute("select album_key, title from library.local_albums").fetchall()
    assert [row["title"] for row in albums] == ["Composer: The Ballet"], "one album, no CD marker in its name"
    detail = PostgresLibraryBrowseRepository(fixture.config).build_album_detail_payload(albums[0]["album_key"])
    assert [(track.get("disc_number"), track["title"]) for track in detail["tracks"]] == [
        (disc, title) for disc, titles in scenes.items() for title in titles], (
        "each disc lists its sheet's tracks, never the image's own track-2 tag")


def test_live_a_box_folder_of_cd_folders_is_one_album(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    entries = []
    box = "Pianist/2008. Quite Great! [CD LR 910~6]"
    concerts = {1: ("Pianist With Band A", "Quite Great!: Hall One, October 21, 1988"),
                3: ("Pianist With Guest B, Guest C", "Quite Great!: Hall One, October 22, 1988"),
                5: ("Pianist With Guest B", "Quite Great!: Club Two, October 23, 1988")}
    for first, (artist, title) in concerts.items():
        for disc in (first, first + 1):
            _add(fixture, entries, f"{box}/CD{disc}/01. Set {disc}.flac", album=title, album_artist=artist,
                 title=f"Set {disc}", number=1, disc=disc, year=2008, seconds=3000 + disc)
    fixture.seed(*entries)
    rows = _albums_by_folder(fixture)
    assert len({row["id"] for row in rows}) == 1, "the box's six CDs are one album"
    assert len(rows) == 6


def test_live_one_file_albums_beside_copies_of_other_albums_songs_are_loose_tracks(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    entries = []
    for number in (1, 2, 3):
        _add(fixture, entries, f"Composer Two/2002 - Space Score/{number:02d}. Space {number}.mp3",
             album="Space Score", album_artist="Composer Two", title=f"Space {number}", number=number, year=2002)
    loose = [_add(fixture, entries, f"Music/!Scores/0{number}. {artist} - {song}.mp3", album=album,
                  album_artist=artist, title=song, number=number, year=1994)
             for number, (artist, album, song) in enumerate((
                 ("Singer A", "Lion Film Special Edition", "Circle Song"),
                 ("Singer B & Singer C", "River Film", "Deliver Song"),
                 ("Singer D", "Lamp Film", "Whole Song")), start=1)]
    copies = [_add(fixture, entries, f"Music/!Scores/1{number}. Space {number}.mp3", album="Space Score",
                   album_artist="Composer Two", title=f"Space {number}", number=number, year=2002)
              for number in (1, 2)]
    fixture.seed(*entries)
    labels = {row["private_path"]: row["label"] for row in _albums_by_folder(fixture)}
    assert {entry["path"]: labels[entry["path"]] for entry in loose} == {entry["path"]: LONE for entry in loose}
    assert {entry["path"]: labels[entry["path"]] for entry in copies} == {entry["path"]: DUPLICATE
                                                                          for entry in copies}


def test_live_two_edition_folders_of_one_album_folder_are_two_albums(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    entries = []
    for folder, songs in (("1996 - Original Edition", ["Opening", "Theme", "March", "Finale"]),
                          ("2001 - Extended Edition", ["Opening", "Prelude", "Theme", "Interlude", "March",
                                                       "Finale"])):
        for number, song in enumerate(songs, start=1):
            _add(fixture, entries, f"Composer Three/1969 - Score/{folder}/{number:02d}. {song}.flac",
                 album="Score", album_artist="Composer Three", title=song, number=number, year=1969)
    fixture.seed(*entries)
    rows = _albums_by_folder(fixture)
    by_folder = {}
    for row in rows:
        folder = "original" if "Original Edition" in row["private_path"] else "extended"
        by_folder.setdefault(folder, set()).add(row["id"])
    assert len(by_folder["original"]) == 1 and len(by_folder["extended"]) == 1
    assert by_folder["original"] != by_folder["extended"], "each edition is an album with its own tracks"


def test_live_a_one_song_single_copied_to_a_second_artist_folder_stays_a_single_never_a_loose_track(
        watcher_repair_inventory):
    """The same one-song single sits in two artist folders. It is an album with a duplicate copy, never a loose
    track: neither file carries the loose-track label, and Loose Tracks lists neither."""
    from music_app.services import library_browse_postgres as browse, loose_track_store

    fixture = watcher_repair_inventory
    entries = []
    for parent in ("Band Four [Heavy Metal]/Band Four", "Band Four/Band Four"):
        _add(fixture, entries, f"{parent}/2015 - One Wave (Single)/01. One Wave.mp3", album="One Wave",
             album_artist="Band Four", title="One Wave", number=1, year=2015, seconds=183)
    fixture.seed(*entries)
    rows = _albums_by_folder(fixture)
    assert {row["label"] for row in rows} <= {None, "", DUPLICATE}, "no file is a loose track"
    assert len({row["id"] for row in rows}) == 1 and None not in {row["id"] for row in rows}
    repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    loose_track_store.prepare(repository._inventory_repository, repository._owned_connection_context)
    loose = repository.build_library_loose_tracks_payload(query_params={})
    listed = json.dumps(loose.get("library_non_album_tracks") or [], default=str)
    assert not any(json.dumps(entry["path"])[1:-1] in listed for entry in entries), "Loose Tracks lists neither copy"
