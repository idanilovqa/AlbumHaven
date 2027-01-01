"""Playlists and Album Tops against real Postgres (migrations 0752 to 0757): a playlist file's songs are found wherever the
library keeps them, each is saved once in the file's order, and an account sees only its own lists. Each test owns
its account and library. All songs are made up."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.services import album_top_updates, playlist_import, saved_lists
from music_app.services.library_inventory_postgres import local_inventory_identity_key
from music_app.services.listen_history_postgres import PendingListenEntry, write_listen_entries
from music_app.services.saved_lists import ALBUM_TOP, PLAYLIST, SavedListError
from tests.py.test_background_jobs_postgres import connect, runtime_url  # noqa: F401 (live fixtures)
from tests.py.test_lastfm_history_import_postgres import _add_album, library  # noqa: F401 (live fixture)
from tests.py.test_playlist_files import fpl

ROOT = "D:\\Music"
ALBUMS = (("Northern Lights", "Dawn", ["Arrival", "Harbour", "Lanterns"]),
          ("Ada Quill", "Letters Home", ["Paper Moon", "Ember"]),
          ("Orlo", "Static Bloom", ["Undertow", "Rooftops", "Slow Water", "Last Train"]))


@pytest.fixture
def music(library):  # noqa: F811
    """Three albums with files."""
    albums = {album: _add_album(library, artist, album, titles) for artist, album, titles in ALBUMS}
    with library.owner_connect() as connection:
        for artist, album, titles in ALBUMS:
            # The library keys an artist by its name; the shared helper gives a random key.
            connection.execute("update library.local_artists set artist_key = %s where library_id = %s and name = %s",
                               (local_inventory_identity_key(artist), library.library_id, artist))
            for number, (track, title) in enumerate(zip(albums[album], titles), 1):
                connection.execute("insert into library.local_track_files (track_id, private_path) values (%s, %s)",
                                   (track, f"{ROOT}\\{artist}\\{album}\\{number:02} {title}.flac"))
        connection.commit()
    yield SimpleNamespace(library=library, account=library.account_id, id=library.library_id, albums=albums)


@pytest.fixture
def db(music):
    with music.library.connect() as connection:
        yield connection
        connection.rollback()


def entry(path: str, artist: str = "", album: str = "", title: str = ""):
    tags = [(name, [value]) for name, value in (("ALBUM", album), ("ARTIST", artist), ("TITLE", title)) if value]
    return f"file://{path}", tags, 0


def read(db, music, *entries, name="Mine.fpl"):
    return playlist_import.preview(db, music.account, music.id, name, fpl(*entries))


def songs(db, saved) -> list[int]:
    return [row["track_id"] for row in saved_lists.read_songs(db, saved)[0]]


def albums_of(db, saved) -> list[int]:
    return [row["album_id"] for row in db.execute(
        """select tracks.album_id from app.saved_list_items items join library.local_tracks tracks on tracks.id = items.track_id
           where items.list_id = %s order by items.place""", (saved["id"],))]


def stored(db, music, saved):
    """The list as it is kept: how many entries, how long it plays."""
    row = saved_lists.find_list(db, music.account, music.id, saved["kind"], saved["ref"])
    return row["count"], row["playing_seconds"]


def imported(db, music, preview, kind):
    return saved_lists.finish_import(db, music.account, music.id, preview["ref"], kind, None)


def test_songs_are_found_by_path_by_folder_and_by_names_and_kept_once_in_order(db, music):
    dawn, letters, bloom = music.albums.values()
    preview = read(
        db, music,
        entry(f"{ROOT}\\Orlo\\Static Bloom\\02 Rooftops.flac"),
        entry("X:\\Old\\Dawn\\01 Arrival.flac", "Northern Lights", "Dawn", "Arrival"),
        entry("X:\\gone\\zz.mp3", "Ada Quill", "Letters Home", "Ember"),
        entry(f"{ROOT}\\Orlo\\Static Bloom\\02 Rooftops.flac"),
        entry("X:\\gone\\nothing.mp3", "Nobody", "None", "Unknown"))
    assert (preview["songs"], preview["repeated"], preview["missing"]) == (3, 1, 1)
    assert preview["missing_names"] == ["Nobody - Unknown"]
    listed = {kind: playlist_import.read_import(db, music.account, music.id, preview["ref"], kind)[0]
              for kind in (PLAYLIST, ALBUM_TOP)}
    assert (len(listed[PLAYLIST]), len(listed[ALBUM_TOP])) == (preview["songs"], preview["albums"])
    named = db.execute("""select tracks.title from app.playlist_imports kept, unnest(kept.track_ids) with ordinality as sent(id, number)
                          join library.local_tracks tracks on tracks.id = sent.id
                          where kept.ref::text = %s order by sent.number""", (preview["ref"],)).fetchall()
    assert [song["title"] for song in listed[PLAYLIST]] == [row["title"] for row in named]
    assert (preview["kind"], preview["title"]) == (PLAYLIST, "Mine")
    saved = imported(db, music, preview, PLAYLIST)
    assert songs(db, saved) == [bloom[1], dawn[0], letters[1]]


def test_a_file_whose_name_begins_with_a_space_is_found_by_its_path(db, music):
    arrival, *_others = music.albums["Dawn"]
    path = f"{ROOT}\\Northern Lights\\Dawn\\ 01 - Arrival.flac"
    with music.library.owner_connect() as owner:
        owner.execute("update library.local_track_files set private_path = %s where track_id = %s", (path, arrival))
        owner.commit()
    assert songs(db, imported(db, music, read(db, music, entry(path)), PLAYLIST)) == [arrival]


def test_a_same_named_file_of_another_song_is_not_taken(db, music):
    preview = read(db, music, entry("X:\\Dawn\\01 Arrival.flac", "Someone", "Other", "Different Song"))
    assert preview["missing"] == 1 and preview["ref"] is None


def test_a_file_whose_tag_cut_its_title_short_is_still_found(db, music):
    """Owner, 2026-12-29: two songs of an album were said to be missing: their ID3v1 tags hold 30 characters."""
    arrival, harbour, _lanterns = music.albums["Dawn"]
    full = "A Rather Ordinary Evening Out By The Quiet Harbour"
    db.execute("update library.local_tracks set title = %s where id = any(%s)", (full[:29].strip(), [arrival, harbour]))
    # Moved to another folder: its names decide. Given from the library's folder down: its path does.
    preview = read(db, music, entry("X:\\Old\\Dawn\\01 Arrival.flac", "Northern Lights", "Another", full),
                   entry("Music\\Northern Lights\\Dawn\\02 Harbour.flac", "Someone", "Other", "Renamed Since"))
    assert (preview["songs"], preview["missing"]) == (2, 0)
    assert songs(db, imported(db, music, preview, PLAYLIST)) == [arrival, harbour]
    # The start of a short title says nothing.
    other = read(db, music, entry("X:\\Dawn\\03 Lanterns.flac", "Someone", "Other", "Lanterns And More"))
    assert other["missing"] == 1


def test_a_missing_song_is_counted_once_and_a_file_type_the_library_does_not_read_is_named(db, music):
    """Owner, 2026-12-29: an album of files the library could not read, listed twice, read as twice as many songs, with no reason.
    The library reads .opus and .ape since; .mpc and .tak stand for what it does not."""
    preview = read(db, music, entry(f"{ROOT}\\Orlo\\Static Bloom\\02 Rooftops.flac"),
                   entry("Music\\Kest\\Dusk\\01 Low.mpc", "Kest", "Dusk", "Low"),
                   entry("D:\\New\\Dusk\\01 Low.mpc", "Kest", "Dusk", "Low"), entry("X:\\gone.mp3", "Kest", "Dusk", "High"))
    assert preview["missing_names"] == ["Kest - Low (.mpc files are not supported yet)", "Kest - High"]
    assert (preview["songs"], preview["missing"], preview["repeated"]) == (1, 2, 1)


def cue_entry(path: str, artist: str, album: str, title: str, number: int, audio: str):
    return f"file://{path}", [("ALBUM", [album]), ("ARTIST", [artist]), ("TITLE", [title])], number, audio


def test_the_songs_of_a_cue_sheet_are_the_librarys_one_file_until_it_splits_it(db, music):
    """Owner, 2026-12-29: an album kept as one file with a cue sheet read as "not found", though it was there."""
    folder = f"{ROOT}\\Kest\\2010 - Dusk"
    whole = _add_album(music.library, "Kest", "Whole", ["Kest - Dusk"])[0]
    # Saved at once: until then it would keep the artist's counts locked, and the album added below would wait forever.
    with music.library.owner_connect() as owner:
        owner.execute("insert into library.local_track_files (track_id, private_path) values (%s, %s)",
                      (whole, f"{folder}\\Kest - Dusk.flac"))
        owner.execute("update library.local_tracks set album_id = null where id = %s", (whole,))
        owner.commit()
    entries = [cue_entry(f"{folder}\\Kest - Dusk.cue", "Kest", "Dusk", title, number, "Kest - Dusk.flac")
               for number, title in enumerate(["Low", "High"], 1)]
    unread = cue_entry("D:\\Music\\Orin\\CDImage.tak.cue", "Orin", "Tide", "Ebb", 1, "CDImage.tak")
    preview = read(db, music, *entries, unread)
    assert (preview["songs"], preview["repeated"], preview["missing"], preview["without_album"]) == (1, 0, 1, 1)
    assert preview["missing_names"] == ["Orin - Ebb (.tak files are not supported yet)"]
    assert songs(db, imported(db, music, preview, PLAYLIST)) == [whole]

    # Once the library has split the file, each entry is its own song, also one whose names were corrected since.
    parts = _add_album(music.library, "Kest", "Dusk", ["Low", "High Again"])
    root = db.execute("insert into library.library_roots (library_id, root_path) values (%s, %s) returning id",
                      (music.id, ROOT)).fetchone()["id"]
    program = db.execute("""insert into library.cue_programs (library_id, library_root_id, source_kind, source_identity,
                              source_bytes, revision_sha256, is_valid, is_active)
                            values (%s, %s, 'external', 'Kest - Dusk.cue', '', %s, true, true) returning id""",
                         (music.id, root, "0" * 64)).fetchone()["id"]
    media = db.execute("""insert into library.cue_media_sources (library_id, library_root_id, private_path)
                          values (%s, %s, %s) returning id""", (music.id, root, f"{folder}\\Kest - Dusk.flac")).fetchone()["id"]
    for place, track in enumerate(parts):
        db.execute("""insert into library.cue_track_segments (track_id, program_id, media_source_id, program_ordinal,
                        start_frame, end_frame, source_revision_sha256) values (%s, %s, %s, %s, %s, %s, %s)""",
                   (track, program, media, place, place * 100, place * 100 + 100, "0" * 64))
    preview = read(db, music, *entries)
    assert (preview["songs"], preview["missing"], preview["kind"]) == (2, 0, ALBUM_TOP)
    saved = imported(db, music, preview, PLAYLIST)
    rows = saved_lists.read_songs(db, saved)[0]
    keys = [db.execute("select track_key from library.local_tracks where id = %s", (track,)).fetchone()["track_key"] for track in parts]
    assert [(row["track_id"], row["path"], row["cue_segment_ref"]) for row in rows] == [
        (track, None, key) for track, key in zip(parts, keys)]
    # Such a song has no file: the page names it by its key.
    assert saved_lists.songs_of_files(db, music.id, [keys[1]]) == {keys[1]: parts[1]}


@pytest.mark.parametrize("path, album, title, found", [
    # An album of the wrong spelling, a title without its article, a longer title, a typo.
    ("X:\\Orlo\\1998 - Static Bloom\\03 - The Slow Water.mp3", "Static Blooms", "The Slow Water", "Slow Water"),
    ("X:\\Orlo\\1998 - Static Bloom\\04.mp3", "Static Bloom", "Last Train (Home)", "Last Train"),
    ("X:\\Orlo\\1998 - Static Bloom\\04.mp3", "Static Bloom", "Last Trian", "Last Train"),
    # No tags at all: the folders and the file's name say it.
    ("X:\\Rock\\Orlo\\[1998] Static Bloom\\CD1\\02. Rooftops.ogg", "", "", "Rooftops"),
    # Another recording, another album, another song.
    ("X:\\Orlo\\1998 - Static Bloom\\04.mp3", "Static Bloom", "Last Train (live)", None),
    ("X:\\Orlo\\Static Bloom\\2. Rooftops (минус).mp3", "", "", None),
    ("X:\\Orlo\\Night Shift\\04.mp3", "Night Shift", "Slow Waters", None),
    ("X:\\Orlo\\Static Bloom\\05.mp3", "Static Bloom", "Overtaken", None),
])
def test_a_song_whose_path_is_gone_is_found_on_the_album_its_tags_or_folders_name(db, music, path, album, title, found):
    """Owner, 2026-12-29: the folder, the artist, the album and the file's name are enough to find it."""
    preview = read(db, music, entry(path, "Orlo" if title else "", album, title))
    if found is None:
        assert preview["missing"] == 1
    else:
        [song], _others = playlist_import.read_import(db, music.account, music.id, preview["ref"], PLAYLIST)
        assert song["title"] == found


def lengths_of(db, tracks) -> list[float]:
    held = {row["id"]: float(row["duration_seconds"]) for row in db.execute(
        "select id, duration_seconds from library.local_tracks where id = any(%s)", (tracks,))}
    return [held[track] for track in tracks]


def test_a_song_under_a_translated_title_is_found_by_its_place_and_length_on_its_folders_album(db, music):
    """PL-21: the library calls the album and its third song something else; the folder's other songs say which it is."""
    bloom = music.albums["Static Bloom"]
    folder = "X:\\Orlo\\1998 - Statisk Blomst\\"
    known = [entry(f"{folder}{number}.mp3", "Orlo", "Statisk Blomst", title) for number, title in ((1, "Undertow"), (2, "Rooftops"))]
    third = entry(f"{folder}3.mp3", "Orlo", "Statisk Blomst", "Langsomt Vann")
    third[1].append(("TRACKNUMBER", ["3"]))
    lengths = lengths_of(db, bloom)
    for length, found in ((lengths[2] + 1, bloom[:3]), (lengths[2] + 9, bloom[:2])):
        data = fpl(*known, third, lengths=(*lengths[:2], length))
        saved = playlist_import.preview(db, music.account, music.id, "Mine.fpl", data)
        listed, _others = playlist_import.read_import(db, music.account, music.id, saved["ref"], PLAYLIST)
        assert [row["id"] for row in listed] == found


def found_ids(db, music, data) -> list[int]:
    saved = playlist_import.preview(db, music.account, music.id, "Mine.fpl", data)
    if saved["ref"] is None:
        return []
    return [row["id"] for row in playlist_import.read_import(db, music.account, music.id, saved["ref"], PLAYLIST)[0]]


def test_a_renamed_folder_with_other_tags_is_known_by_its_files_names_and_lengths(db, music):
    """Owner, 2026-12-30: albums whose folder and tags were translated or corrected since were said to be missing."""
    dawn = music.albums["Dawn"]
    lengths = lengths_of(db, dawn)
    sent = [entry(f"X:\\Nord\\Morgen\\{number:02} {name}.flac", "Nord", "Morgen", title) for number, (name, title) in enumerate(
        (("Arrival", "Ankunft"), ("Harbour", "Hafen"), ("Lanterns", "Laternen")), 1)]
    assert found_ids(db, music, fpl(*sent, lengths=lengths)) == dawn
    # A file of quite another length is another one, and one file alone says nothing.
    assert found_ids(db, music, fpl(*sent, lengths=(*lengths[:2], lengths[2] + 9))) == dawn[:2]
    assert found_ids(db, music, fpl(sent[0], lengths=lengths[:1])) == []


def test_a_song_of_another_title_is_found_by_its_number_and_length_on_the_album_named(db, music):
    third = music.albums["Static Bloom"][2]
    [length] = lengths_of(db, [third])
    sent = entry("X:\\gone\\a.mp3", "Orlo", "Static Bloom", "Langsomt Vann")
    sent[1].append(("TRACKNUMBER", ["3"]))
    assert found_ids(db, music, fpl(sent, lengths=(length + 0.5,))) == [third]
    assert found_ids(db, music, fpl(sent, lengths=(length + 3,))) == []


def numbered(folder: str, number: int, title: str, artist: str = "Orlo", album: str = "Statisk Blomst"):
    path, tags, subsong = entry(f"X:\\{folder}\\{number} {title}.mp3", artist, album, title)
    return path, [*tags, ("TRACKNUMBER", [str(number)])], subsong


def test_an_album_listed_under_its_old_and_its_new_titles_is_found_under_both(db, music):
    """Owner's playlists, 2026-12-30: the old title was said to be missing, as the new one had the song already."""
    bloom = music.albums["Static Bloom"][:3]
    lengths = lengths_of(db, bloom)
    titles = ("Undertow", "Rooftops", "Langsomt Vann", "Slow Water")
    sent = [numbered("Blomst", number, title) for number, title in zip((1, 2, 3, 3), titles)]
    preview = playlist_import.preview(db, music.account, music.id, "Mine.fpl", fpl(*sent, lengths=(*lengths, lengths[2])))
    assert (preview["missing"], preview["songs"], preview["repeated"]) == (0, 3, 1)


def test_a_guests_song_is_found_on_the_album_of_its_folders_other_songs(db, music):
    bloom = music.albums["Static Bloom"][:3]
    guest = db.execute("insert into library.local_artists (library_id, artist_key, name) values (%s, 'vesper', 'Vesper') returning id",
                       (music.id,)).fetchone()["id"]
    db.execute("update library.local_tracks set artist_id = %s where id = %s", (guest, bloom[2]))
    sent = [numbered("Blomst", 1, "Undertow"), numbered("Blomst", 2, "Rooftops"),
            numbered("Blomst", 3, "Slow Water", "Somebody with Vesper")]
    assert found_ids(db, music, fpl(*sent, lengths=lengths_of(db, bloom))) == bloom


def test_a_collection_in_its_own_order_says_nothing_about_a_song_of_another_title(db, music):
    bloom = music.albums["Static Bloom"][:3]
    lengths = lengths_of(db, bloom)
    sent = [numbered("Best", 7, "Undertow", album="The Best"), numbered("Best", 9, "Rooftops", album="The Best"),
            numbered("Best", 3, "Evening Star", album="The Best")]
    assert found_ids(db, music, fpl(*sent, lengths=lengths)) == bloom[:2]


def test_of_an_artists_recordings_of_one_title_the_one_as_long_is_taken(db, music):
    [other] = _add_album(music.library, "Orlo", "Evenings", ["Rooftops"])
    db.execute("insert into library.local_track_files (track_id, private_path) values (%s, %s)", (other, f"{ROOT}\\Evenings\\1.flac"))
    for song in (other, music.albums["Static Bloom"][1]):
        sent = entry("X:\\gone\\a.mp3", "Orlo", "A Forgotten Collection", "Rooftops")
        assert found_ids(db, music, fpl(sent, lengths=lengths_of(db, [song]))) == [song]


def test_an_album_is_found_under_another_name_of_its_artist_when_its_songs_agree(db, music):
    """Owner, 2026-12-30: "X & His Band" in the playlist, "X" in the library, the folder on another drive."""
    bloom = music.albums["Static Bloom"]
    lengths = lengths_of(db, bloom)
    titles = ("Undertow", "Rooftops", "Slow Water", "Last Train")
    sent = [entry(f"X:\\Orlo & Her Band\\1998 - Static Bloom\\{number}.mp3", "Orlo & Her Band", "Static Bloom", title)
            for number, title in enumerate(titles, 1)]
    assert found_ids(db, music, fpl(*sent, lengths=lengths)) == bloom
    # The same titles in quite other lengths are another artist's album, and one song is no album.
    assert found_ids(db, music, fpl(*sent, lengths=[length + 30 for length in lengths])) == []
    assert found_ids(db, music, fpl(sent[0], lengths=lengths[:1])) == []


@pytest.mark.parametrize("name", ["Órlo", "Ørlo"])
def test_an_artist_is_found_whatever_its_accents_and_script(db, music, name):
    db.execute("update library.local_artists set name = %s, artist_key = %s where library_id = %s and name = 'Orlo'",
               (name, name.lower(), music.id))
    assert read(db, music, entry("X:\\gone\\1.mp3", "Orlo", "Static Bloom", "Rooftops"))["missing"] == 0


def test_a_renamed_artist_is_found_by_its_new_name_only(db, music):
    song = entry("X:\\gone\\1.mp3", "Orlo", "Static Bloom", "Rooftops")
    assert read(db, music, song)["missing"] == 0
    kept = "select spelled from library.local_artist_spellings where library_id = %s and name = %s"
    assert db.execute(kept, (music.id, "Orlo")).fetchone()["spelled"] == "orlo"
    db.execute("update library.local_artists set name = 'Vesper', artist_key = 'vesper' where library_id = %s and name = 'Orlo'", (music.id,))
    assert db.execute(kept, (music.id, "Vesper")).fetchone()["spelled"] is None
    assert read(db, music, song)["missing"] == 1
    assert read(db, music, entry("X:\\gone\\1.mp3", "The Vésper", "Static Bloom", "Rooftops"))["missing"] == 0


def test_a_deleted_artist_leaves_no_spelling_behind(music):
    kept = "select 1 from library.local_artist_spellings where library_id = %s and name = %s"
    with music.library.owner_connect() as owner:
        owner.execute("insert into library.local_artists (library_id, artist_key, name) values (%s, 'gone', 'Gone')", (music.id,))
        assert owner.execute(kept, (music.id, "Gone")).fetchone()
        owner.execute("delete from library.local_artists where library_id = %s and name = 'Gone'", (music.id,))
        assert owner.execute(kept, (music.id, "Gone")).fetchone() is None


def test_another_artists_song_of_the_same_name_on_an_album_of_the_same_name_is_not_taken(db, music):
    [nothing] = _add_album(music.library, "Somebody", "Elsewhere", ["Nothing"])
    db.execute("insert into library.local_track_files (track_id, private_path) values (%s, %s)",
               (nothing, f"{ROOT}\\Somebody\\Elsewhere\\1.flac"))
    data = fpl(entry("X:\\Orlo\\Dawn\\1.mp3", "Somebody", "Static Bloom", "Rooftops"), lengths=(900.0,))
    assert playlist_import.preview(db, music.account, music.id, "Mine.fpl", data)["missing"] == 1


def test_a_song_on_two_copies_of_its_album_is_found_once(db, music):
    copy = _add_album(music.library, "Orlo", "Static Bloom (Deluxe)", ["Rooftops", "Rooftops (No Voice)"])
    for track in copy:
        db.execute("insert into library.local_track_files (track_id, private_path) values (%s, %s)", (track, f"{ROOT}\\copy\\{track}.flac"))
    preview = read(db, music, entry("X:\\gone\\1.mp3", "Orlo", "Static Bloom", "Rooftops"))
    assert (preview["songs"], preview["missing"]) == (1, 0)


def test_a_file_is_imported_as_its_owner_changed_it(db, music):
    dawn, letters, bloom = music.albums.values()
    preview = read(db, music, *whole_albums(music, "Letters Home", "Dawn"))
    ids = {row["title"]: row["id"] for row in db.execute("select id, title from library.local_albums where library_id = %s", (music.id,))}
    saved = saved_lists.finish_import(db, music.account, music.id, preview["ref"], ALBUM_TOP, None,
                                      {"album_ids": [ids["Static Bloom"], ids["Dawn"]]}, added=bloom, dropped=letters)
    assert saved["count"] == 2 and albums_of(db, saved) == [ids["Static Bloom"], ids["Dawn"]]
    preview = read(db, music, *whole_albums(music, "Dawn"))
    with pytest.raises(SavedListError, match="Nothing is left"):
        saved_lists.finish_import(db, music.account, music.id, preview["ref"], PLAYLIST, None, dropped=dawn)


def test_a_deleted_file_is_not_found(db, music):
    db.execute("""update library.local_track_files set metadata = '{"scan_cache": {"stale": true}}' where track_id = %s""",
               (music.albums["Dawn"][0],))
    preview = read(db, music, entry(f"{ROOT}\\Northern Lights\\Dawn\\01 Arrival.flac"))
    assert preview["missing"] == 1


def whole_albums(music, *albums):
    artists = {"Dawn": "Northern Lights", "Letters Home": "Ada Quill"}
    names = {"Dawn": ["Arrival", "Harbour", "Lanterns"], "Letters Home": ["Paper Moon", "Ember"]}
    return [entry(f"{ROOT}\\{artists[a]}\\{a}\\{n:02} {t}.flac") for a in albums for n, t in enumerate(names[a], 1)]


def test_whole_albums_are_suggested_and_saved_as_an_album_top_in_order(db, music):
    preview = read(db, music, *whole_albums(music, "Letters Home", "Dawn", "Letters Home"))
    assert (preview["kind"], preview["albums"], preview["whole_albums"], preview["repeated"]) == (ALBUM_TOP, 2, 2, 2)
    saved = imported(db, music, preview, ALBUM_TOP)
    assert saved["count"] == 2
    titles = [db.execute("select title from library.local_albums where id = %s", (album,)).fetchone()["title"]
              for album in albums_of(db, saved)]
    assert titles == ["Letters Home", "Dawn"]
    with pytest.raises(SavedListError):
        imported(db, music, preview, ALBUM_TOP)


def test_adding_again_changes_nothing_and_removing_a_song_takes_its_album_off_a_top(db, music):
    dawn, letters, _bloom = music.albums.values()
    top = saved_lists.create_list(db, music.account, music.id, ALBUM_TOP, "  Best   of ")
    assert top["title"] == "Best of"
    assert saved_lists.add_songs(db, top, [dawn[1], dawn[0], letters[0]]) == 2
    assert saved_lists.add_songs(db, top, [dawn[2]]) == 0
    assert saved_lists.remove_songs(db, top, [dawn[2]]) == 1
    # What the page compares to tell a rename from new entries.
    db.execute("update app.saved_lists set updated_at = '2026-01-01' where id = %s", (top["id"],))
    [before] = saved_lists.read_lists(db, music.account, music.id, ALBUM_TOP)
    saved_lists.rename_list(db, top, "Best yet")
    [renamed] = saved_lists.read_lists(db, music.account, music.id, ALBUM_TOP)
    assert before == {"ref": top["ref"], "title": "Best of", "count": 1, "changed": renamed["changed"],
                      "covers": [{"cover_path": None}]}
    assert renamed["title"] == "Best yet"
    saved_lists.add_songs(db, top, dawn)
    assert saved_lists.read_lists(db, music.account, music.id, ALBUM_TOP)[0]["changed"] != renamed["changed"]


def test_an_album_top_plays_as_long_as_its_albums(db, music):
    dawn, letters, _bloom = music.albums.values()
    db.execute("update library.local_tracks set duration_seconds = 100 where id = any(%s)", (dawn,))
    db.execute("update library.local_tracks set duration_seconds = 10 where id = any(%s)", (letters,))
    top = saved_lists.create_list(db, music.account, music.id, ALBUM_TOP, "Best of")
    saved_lists.add_songs(db, top, [dawn[0], letters[0]])
    whole = 100 * len(dawn) + 10 * len(letters)
    assert stored(db, music, top) == (2, whole)
    # A list made before the length counted whole albums.
    db.execute("update app.saved_lists set playing_seconds = 1 where id = %s", (top["id"],))
    db.execute((Path(__file__).parents[2] / "migrations/postgres/0754_album_top_playing_time.sql").read_text("utf-8"))
    assert stored(db, music, top) == (2, whole)
    saved_lists.remove_songs(db, top, [dawn[1]])
    assert stored(db, music, top) == (1, 10 * len(letters))


def test_a_playlist_is_read_in_pages(db, music):
    everything = [track for album in music.albums.values() for track in album]
    saved = saved_lists.create_list(db, music.account, music.id, PLAYLIST, "All")
    saved_lists.add_songs(db, saved, everything + everything)
    first, after = saved_lists.read_songs(db, saved, limit=5)
    rest, end = saved_lists.read_songs(db, saved, after=after, limit=5)
    assert stored(db, music, saved) == (9, sum(row["duration_seconds"] for row in first + rest))
    assert saved_lists.remove_songs(db, saved, everything[:4] + everything[:1]) == 4
    assert stored(db, music, saved) == (5, sum(row["duration_seconds"] for row in (first + rest)[4:]))
    assert [row["track_id"] for row in first + rest] == everything and end is None


def test_a_song_is_moved_after_another_and_only_the_songs_it_passes_change(db, music):
    playlist = saved_lists.create_list(db, music.account, music.id, PLAYLIST, "Late night")
    songs = _add_album(music.library, "Orlo", "Tides", [f"Song {number}" for number in range(6)])
    saved_lists.add_songs(db, playlist, songs)
    saved_lists.remove_songs(db, playlist, [songs[2]])

    def order():
        return [(row["track_id"], row["position"]) for row in db.execute(
            "select track_id, position from app.saved_list_items where list_id = %s order by position", (playlist["id"],))]

    a, b, _, c, d, e = songs
    places = [position for _song, position in order()]
    for song, after, expected in ((a, c, [b, c, a, d, e]), (e, None, [e, b, c, a, d]), (d, e, [e, d, b, c, a]),
                                  (d, e, [e, d, b, c, a]), (e, a, [d, b, c, a, e])):
        saved_lists.move_song(db, playlist, song, after)
        assert order() == list(zip(expected, places))
    for song, after in ((songs[2], a), (a, songs[2])):
        with pytest.raises(saved_lists.SavedListError, match="no longer in the playlist"):
            saved_lists.move_song(db, playlist, song, after)
    assert order() == list(zip([d, b, c, a, e], places))


def test_a_tops_covers_are_its_most_played_albums_and_follow_new_plays(db, music):
    top = saved_lists.create_list(db, music.account, music.id, ALBUM_TOP, "Best of")
    songs = [_add_album(music.library, "Orlo", f"Album {number}", ["One"])[0] for number in range(6)]
    db.execute("update library.local_albums set cover_path = title where library_id = %s", (music.id,))
    saved_lists.add_songs(db, top, songs)

    def covers():
        [listed] = saved_lists.read_lists(db, music.account, music.id, ALBUM_TOP)
        return [cover["cover_path"] for cover in listed["covers"]]

    # Without any play, the first ones.
    assert covers() == ["Album 0", "Album 1", "Album 2", "Album 3"]

    def listen(song, *names):
        written = []
        for name in names:
            row = db.execute(
                """insert into integration.listen_history (account_id, library_id, track_id, track_key, played_at,
                     source_family, source_entry_id)
                   values (%s, %s, %s, %s, now(), 'rendered_local_listen_session', %s) returning id""",
                (music.account, music.id, song, name, name)).fetchone()
            written.append(PendingListenEntry({"id": name, "scrobbled": True}, music.account, music.id, row["id"]))
        write_listen_entries(db, written)

    listen(songs[5], "a", "b")
    listen(songs[2], "c")
    assert covers() == ["Album 5", "Album 2", "Album 0", "Album 1"]
    # A play has its own album counted anew, not the whole top.
    db.execute("update app.saved_list_items set plays = 7 where list_id = %s and track_id = %s", (top["id"], songs[0]))
    listen(songs[2], "d")
    assert covers() == ["Album 0", "Album 2", "Album 5", "Album 1"]
    db.execute("update app.saved_list_items set plays = 0 where list_id = %s and track_id = %s", (top["id"], songs[0]))
    # An album with no cover comes last, and one taken off the top goes.
    db.execute("update library.local_albums set cover_path = null where title = 'Album 2' and library_id = %s", (music.id,))
    saved_lists.remove_songs(db, top, [songs[5]])
    assert covers() == ["Album 0", "Album 1", "Album 3", "Album 4"]
    # foobar2000's plays do not count while they are only a preview.
    db.execute("insert into integration.foobar_sources (account_id, library_id, kind, location, zone)"
               " values (%s, %s, 'folder', 'C:\\foobar2000', 'UTC')", (music.account, music.id))
    db.execute("insert into integration.foobar_track_plays (account_id, track_id, foobar_plays, undated, only_foobar, shared,"
               " uncertain) values (%s, %s, 9, 0, 9, 0, 0)", (music.account, songs[4]))
    saved_lists.forget_covers(db, music.account, [songs[4]])
    assert covers() == ["Album 0", "Album 1", "Album 3", "Album 4"]
    # Its order decides between albums played as often.
    saved_lists.change_top(db, top, {"album_ids": albums_of(db, top)[::-1]})
    assert covers() == ["Album 4", "Album 3", "Album 1", "Album 0"]


def test_a_page_goes_on_to_the_song_asked_for(db, music, monkeypatch):
    everything = [track for album in music.albums.values() for track in album]
    saved = saved_lists.create_list(db, music.account, music.id, PLAYLIST, "All")
    saved_lists.add_songs(db, saved, everything)

    def page(through, after=0):
        rows, following = saved_lists.read_songs(db, saved, after=after, limit=2, through=through)
        return [row["track_id"] for row in rows], following is not None

    assert page(everything[4]) == (everything[:6], True), "whole pages"
    assert page(everything[0]) == (everything[:2], True)
    assert page(-1) == (everything[:2], True), "a song the list does not hold"
    monkeypatch.setattr(saved_lists, "REACH_LIMIT", 4)
    assert page(everything[8]) == (everything[:4], True), "never further than the longest page"


def test_a_song_added_to_the_library_again_returns_to_its_place(db, music):
    dawn = music.albums["Dawn"]
    saved = saved_lists.create_list(db, music.account, music.id, PLAYLIST, "Mine")
    saved_lists.add_songs(db, saved, dawn)
    db.execute("update app.saved_list_items set track_id = null where list_id = %s and track_id = %s",
               (saved["id"], dawn[1]))
    assert songs(db, saved) == [dawn[0], dawn[2]]
    playlist_import.relink(db, saved["id"], music.id)
    assert songs(db, saved) == dawn


def test_another_account_has_no_such_list(db, music):
    saved = saved_lists.create_list(db, music.account, music.id, PLAYLIST, "Mine")
    assert saved_lists.find_list(db, music.account + 1, music.id, PLAYLIST, saved["ref"]) is None
    assert saved_lists.find_list(db, music.account, music.id, ALBUM_TOP, saved["ref"]) is None
    assert saved_lists.find_list(db, music.account, music.id, PLAYLIST, "not-a-ref") is None


def test_the_library_search_finds_albums_and_songs_by_title_and_artist(db, music):
    assert [row["title"] for row in saved_lists.search_library(db, music.id, "quill", ALBUM_TOP)] == ["Letters Home"]
    assert [row["title"] for row in saved_lists.search_library(db, music.id, "roof", PLAYLIST)] == ["Rooftops"]
    # Owner, 2026-12-29: a band and a song find the albums too. A band's own albums come first.
    found = lambda words: [(row["title"], row["song"]) for row in saved_lists.search_library(db, music.id, words, ALBUM_TOP)]
    assert found("rooftops") == [("Static Bloom", "Rooftops")]
    assert found("orlo") == [("Static Bloom", None)]
    db.execute("update library.local_albums set title = 'Rooftops' where title = 'Letters Home'")
    assert found("rooftops") == [("Rooftops", None), ("Static Bloom", "Rooftops")]
    assert saved_lists.search_library(db, music.id, "100%", PLAYLIST) == []


def test_the_file_name_lookup_reads_its_index_alone(music):
    with music.library.owner_connect() as owner:
        # Enough files, counted, that reading any whole index costs more. None of it is committed.
        owner.execute("""insert into library.local_track_files (track_id, private_path)
                         select %s::bigint, %s::text || number || '.flac' from generate_series(1, 2000) number""",
                      (music.albums["Dawn"][0], f"{ROOT}\\Many\\"))
        owner.execute("analyze library.local_track_files")
        owner.execute("set local enable_seqscan = off")
        owner.execute("set local enable_bitmapscan = off")
        plan = "\n".join(row["QUERY PLAN"] for row in owner.execute(
            r"""explain select track_id, private_path from library.local_track_files
                where lower(btrim(regexp_replace(coalesce(private_path, ''), '^.*[\\/]', ''))) = any(%s)
                  and scan_cache_stale is false""", (["a", "b"],)))
        owner.rollback()
    assert "Index Only Scan using local_track_files_playlist_idx" in plan


def test_an_album_top_is_read_in_pages_of_the_gallerys_stored_albums_in_its_order(db, music, monkeypatch):
    from psycopg.types.json import Jsonb

    from music_app.services import gallery_projection_postgres as gallery

    view_state = {"gallery_scope": "all", "visible_library_categories": ["main_library"]}
    scope = gallery.gallery_projection_scope_key(view_state)
    context = {"library_id": music.id, "generation": 1, "incremental_membership": True}
    everything = [track for album in reversed(music.albums.values()) for track in album]
    saved = saved_lists.create_list(db, music.account, music.id, ALBUM_TOP, "Best")
    assert saved_lists.add_songs(db, saved, everything) == 3
    assert gallery.load_saved_list_occurrences(db, context, view_state, saved["id"]) is None
    with music.library.owner_connect() as owner:
        owner.execute("insert into library.gallery_projection_state (library_id, generation) values (%s, 1) on conflict do nothing",
                      (music.id,))
        owner.execute("""insert into library.gallery_membership_headers (library_id, scope_key, source_generation,
                           builder_version, revision, view_state, album_count, occurrence_count)
                         values (%s, %s, 1, %s, %s, %s, 3, 4)""",
                      (music.id, scope, gallery.BUILDER_VERSION, "a" * 64, Jsonb(view_state)))
        # A jointly credited album has one stored row per artist.
        for album in owner.execute("select id, album_key, title from library.local_albums where library_id = %s", (music.id,)).fetchall():
            for artist in ("one", "two") if album["title"] == "Dawn" else ("one",):
                owner.execute("""insert into library.gallery_membership_entries (library_id, scope_key, artist_id, album_key,
                                   artist_sort, artist_display, album_year, album_sort, payload)
                                 values (%s, %s, %s, %s, '{}', '', 2000, '', %s)""",
                              (music.id, scope, artist, album["album_key"], Jsonb({"album_id": album["id"], "track_count": 2})))
        owner.commit()
    monkeypatch.setattr(gallery, "SAVED_LIST_PAGE", 2)
    def page(**options):
        return gallery.load_saved_list_occurrences(db, context, view_state, saved["id"], **options)

    first, cursor, _kept = page()
    rest, end, _kept = page(cursor=cursor)
    in_order = albums_of(db, saved)
    assert [(number, row["album_id"]) for number, row in first + rest] == list(enumerate(in_order, 1))
    assert len(first) == 2 and end is None
    # Rated and Not rated: an album keeps its number in the whole top; a cleared rating is none.
    keys = {row["id"]: row["album_key"] for row in db.execute(
        "select id, album_key from library.local_albums where library_id = %s", (music.id,))}
    for album, rating in ((in_order[1], 8), (in_order[2], None)):
        db.execute("insert into app.album_ratings (account_id, library_id, album_key, rating, provenance) "
                   "values (%s, %s, %s, %s, 'user')", (music.account, music.id, keys[album], rating))
    named = lambda answer: ([(number, row["album_id"]) for number, row in answer[0]], answer[2])  # noqa: E731
    assert named(page(rated=True)) == ([(2, in_order[1])], 1)
    assert named(page(rated=False)) == ([(1, in_order[0]), (3, in_order[2])], 2)
    # A place left by a removed album leaves no gap in the numbers.
    saved_lists.remove_songs(db, saved, music.albums["Letters Home"])
    assert [number for number, _row in page()[0]] == [1, 2]


@pytest.mark.parametrize("kind", [PLAYLIST, ALBUM_TOP])
def test_adding_reads_the_list_once_however_many_songs_are_added(db, music, kind):
    """A whole library's import into an empty table scanned the growing list again for every song."""
    def reads():
        return db.execute("""select coalesce(seq_scan, 0) + coalesce(idx_scan, 0) as reads from pg_stat_xact_user_tables
                             where relid = 'app.saved_list_items'::regclass""").fetchone()["reads"]

    everything = [track for album in music.albums.values() for track in album]
    saved = saved_lists.create_list(db, music.account, music.id, kind, "All")
    before = reads()
    first = saved_lists.add_songs(db, saved, everything + everything[:2])
    # Once for its last position, once for a top's last place, and once for what it holds.
    assert reads() - before <= (2 if kind == PLAYLIST else 3)
    assert first == (len(everything) if kind == PLAYLIST else len(music.albums))
    assert saved_lists.add_songs(db, saved, everything) == 0 and stored(db, music, saved)[0] == first


# ---- An Album Top's order (owner, 2026-12-29)

def top_of(db, music, *titles, **settings):
    saved = saved_lists.create_list(db, music.account, music.id, ALBUM_TOP, "Best", settings)
    saved_lists.add_songs(db, saved, [music.albums[title][0] for title in titles or music.albums])
    return saved


def titles_of(db, saved):
    return [album["title"] for album in saved_lists.read_albums(db, saved)]


def dated(db, music, **years):
    for title, year in years.items():
        db.execute("update library.local_albums set release_year = %s where library_id = %s and title = %s",
                   (year, music.id, title.replace("_", " ")))


def test_an_album_top_is_sorted_by_year_or_artist_and_back(db, music):
    dated(db, music, Dawn=2004, Letters_Home=1998)
    top = top_of(db, music)
    added = ["Dawn", "Letters Home", "Static Bloom"]
    assert titles_of(db, top) == added
    for order, titles in (("year", ["Letters Home", "Dawn", "Static Bloom"]),
                          ("artist", ["Letters Home", "Dawn", "Static Bloom"]), ("original", added)):
        top = saved_lists.change_top(db, top, {"order": order})
        assert titles_of(db, top) == titles, order
    with pytest.raises(SavedListError):
        saved_lists.change_top(db, top, {"order": "custom"})


def test_an_album_added_to_a_sorted_top_takes_its_place(db, music):
    dated(db, music, Dawn=2004, Letters_Home=1998, Static_Bloom=2001)
    top = top_of(db, music, "Dawn", "Letters Home", order="year")
    saved_lists.add_songs(db, top, music.albums["Static Bloom"])
    assert titles_of(db, top) == ["Letters Home", "Static Bloom", "Dawn"]


def test_albums_moved_by_hand_stay_and_new_ones_go_to_the_end(db, music):
    top = top_of(db, music, "Dawn", "Letters Home")
    first, second = [album["id"] for album in saved_lists.read_albums(db, top)]
    top = saved_lists.change_top(db, top, {"album_ids": [second, first]})
    assert top["album_order"] == "custom" and titles_of(db, top) == ["Letters Home", "Dawn"]
    saved_lists.add_songs(db, top, music.albums["Static Bloom"])
    assert titles_of(db, top) == ["Letters Home", "Dawn", "Static Bloom"]
    # An album added meanwhile in another window is not in the order sent: it follows the others.
    saved_lists.change_top(db, top, {"album_ids": [first, second]})
    assert titles_of(db, top) == ["Dawn", "Letters Home", "Static Bloom"]
    assert titles_of(db, saved_lists.change_top(db, top, {"order": "original"})) == ["Dawn", "Letters Home", "Static Bloom"]


def test_the_order_arranged_by_hand_can_be_taken_again_after_sorting(db, music):
    top = top_of(db, music, "Dawn", "Letters Home")
    first, second = [album["id"] for album in saved_lists.read_albums(db, top)]
    saved_lists.change_top(db, top, {"album_ids": [second, first]})

    def reread():
        return saved_lists.find_list(db, music.account, music.id, ALBUM_TOP, top["ref"])

    saved_lists.change_top(db, reread(), {"order": "artist"})
    saved_lists.change_top(db, reread(), {"order": "original"})
    assert titles_of(db, top) == ["Dawn", "Letters Home"]
    # Added while the top stood in another order: it has no place by hand yet and stands last.
    saved_lists.add_songs(db, reread(), music.albums["Static Bloom"])
    saved_lists.change_top(db, reread(), {"order": "custom"})
    assert titles_of(db, top) == ["Letters Home", "Dawn", "Static Bloom"]


def test_settings_that_are_not_sent_stay(db, music):
    top = top_of(db, music, order="year", show_positions=False)
    saved_lists.change_top(db, top, {"load_new_albums": True})
    kept = saved_lists.find_list(db, music.account, music.id, ALBUM_TOP, top["ref"])
    assert (kept["album_order"], kept["show_positions"], kept["load_new_albums"]) == ("year", False, True)


def test_a_top_keeps_how_it_is_shown(db, music):
    top = top_of(db, music, "Dawn", order="artist", group_artists=True, positions_on_cover=True)
    saved_lists.change_top(db, top, {"positions_on_cover": False})
    kept = saved_lists.find_list(db, music.account, music.id, ALBUM_TOP, top["ref"])
    assert [kept[name] for name in saved_lists.SWITCHES] == [True, False, True, True, False]


def test_a_chronological_relisten_of_connected_bands_is_told_from_other_tops(db, music, monkeypatch):
    monkeypatch.setattr(playlist_import, "RELISTEN_ALBUMS", 3)
    dated(db, music, Dawn=1998, Letters_Home=2001, Static_Bloom=2004)
    everything = [track for album in music.albums.values() for track in album]
    assert not playlist_import._is_relisten(db, everything), "the bands are not connected"
    connect_bands(db, music, "Northern Lights", "Ada Quill")
    assert playlist_import._is_relisten(db, everything)
    assert not playlist_import._is_relisten(db, everything[::-1]), "the years go back"


# ---- New albums of the top's artists

def connect_bands(db, music, one, other):
    db.execute("""insert into library.local_artist_family_links_current (library_id, artist_id, related_artist_id,
                    relationship_weight, source_family)
                  select %(library)s, one.id, other.id, 1, 'test' from library.local_artists one, library.local_artists other
                  where one.library_id = %(library)s and one.name = %(one)s
                    and other.library_id = %(library)s and other.name = %(other)s""",
               {"library": music.id, "one": one, "other": other})


def new_album(db, music, artist, title):
    """An album the library reads now, in the test's own transaction."""
    artist_id = db.execute(
        """insert into library.local_artists (library_id, artist_key, name) values (%s, %s, %s)
           on conflict (library_id, artist_key) do update set name = excluded.name returning id""",
        (music.id, local_inventory_identity_key(artist), artist)).fetchone()["id"]
    album_id = db.execute(
        """insert into library.local_albums (library_id, artist_id, album_key, title, first_seen_at)
           values (%s, %s, %s, %s, clock_timestamp()) returning id""", (music.id, artist_id, title, title)).fetchone()["id"]
    track_id = db.execute(
        """insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, first_seen_at)
           values (%s, %s, %s, %s, 'One', clock_timestamp()) returning id""",
        (music.id, album_id, artist_id, f"{title}-1")).fetchone()["id"]
    return SimpleNamespace(id=album_id, song=track_id)


def test_a_top_loads_new_albums_of_its_artists_and_their_family(db, music):
    db.execute("select set_config('lock_timeout', '10s', true)")
    top = top_of(db, music, "Dawn", load_new_albums=True)
    connect_bands(db, music, "Northern Lights", "Orlo")
    own, family, other = (new_album(db, music, artist, title) for artist, title in (
        ("Northern Lights", "Dusk"), ("Orlo", "Second Bloom"), ("Ada Quill", "Letters Away")))
    ids = [own.id, family.id, other.id]
    assert album_top_updates.follow_library(db, top["id"], ids) == 2
    assert titles_of(db, top) == ["Dawn", "Dusk", "Second Bloom"], "Orlo's older album is not loaded"
    assert album_top_updates.follow_library(db, top["id"], ids) == 0
    # One taken out stays out, until its owner puts it back.
    saved_lists.remove_songs(db, top, [own.song])
    assert album_top_updates.follow_library(db, top["id"], None) == 0
    saved_lists.add_songs(db, top, [own.song])
    assert titles_of(db, top) == ["Dawn", "Second Bloom", "Dusk"]


def test_a_top_that_does_not_load_albums_and_a_renamed_album_stay_as_they_are(db, music):
    top = top_of(db, music, "Dawn")
    added = new_album(db, music, "Northern Lights", "Dusk")
    assert album_top_updates.follow_library(db, top["id"], [added.id]) == 0
    saved_lists.change_top(db, top, {"load_new_albums": True})
    assert album_top_updates.follow_library(db, top["id"], None) == 0, "the library had it before"
    # An old album under a new name: a new row, its old songs.
    db.execute("update library.local_albums set first_seen_at = clock_timestamp() where id = %s", (added.id,))
    assert album_top_updates.follow_library(db, top["id"], [added.id]) == 0


def test_turning_the_loading_on_offers_what_the_artists_released_since(db, music):
    dated(db, music, Dawn=2004)
    top = top_of(db, music, "Dawn")
    for artist, title, year in (("Northern Lights", "Dusk", 2010), ("Northern Lights", "Before", 1999), ("Ada Quill", "Away", 2020)):
        added = new_album(db, music, artist, title)
        db.execute("update library.local_albums set release_year = %s where id = %s", (year, added.id))
        db.execute("insert into library.local_track_files (track_id, private_path) values (%s, %s)", (added.song, f"{ROOT}\\{title}.flac"))

    def offered():
        return [album["title"] for album in album_top_updates.newer_albums(db, top)]

    gone = new_album(db, music, "Northern Lights", "No files left")
    db.execute("update library.local_albums set release_year = 2015 where id = %s", (gone.id,))
    assert offered() == ["Dusk"], "neither the older album, nor another artist's, nor one without files"
    saved_lists.add_songs(db, top, [db.execute("select id from library.local_tracks where track_key = 'Dusk-1'").fetchone()["id"]])
    assert offered() == []


def test_one_compilation_never_loads_the_others(db, music):
    first = new_album(db, music, "Various Artists", "Summer Hits")
    top = saved_lists.create_list(db, music.account, music.id, ALBUM_TOP, "Best", {"load_new_albums": True})
    saved_lists.add_songs(db, top, [first.song])
    second = new_album(db, music, "Various Artists", "Winter Hits")
    assert album_top_updates.follow_library(db, top["id"], [second.id]) == 0


def test_a_sorted_top_is_sorted_again_when_a_year_changes(db, music):
    dated(db, music, Dawn=1998, Letters_Home=2001, Static_Bloom=2004)
    top = top_of(db, music, order="year")
    by_hand = top_of(db, music, "Dawn")
    dated(db, music, Dawn=2010)
    changed = [db.execute("select album_id from library.local_tracks where id = %s", (music.albums["Dawn"][0],)).fetchone()["album_id"]]
    assert [row["id"] for row in album_top_updates.concerned_tops(db, music.id, changed)] == [top["id"]], by_hand["id"]
    album_top_updates.follow_library(db, top["id"], changed)
    assert titles_of(db, top) == ["Letters Home", "Static Bloom", "Dawn"]


def test_changed_albums_wait_in_one_job_and_only_for_a_top_that_needs_them(db, music):
    def waiting():
        return [row["albums"] for row in db.execute(
            "select payload -> 'album_ids' as albums from ops.background_jobs where kind = %s and dedupe_key = %s",
            (album_top_updates.FOLLOW_JOB_KIND, str(music.id)))]

    top = top_of(db, music)
    album_top_updates.note_changed_albums(db, music.id, [3])
    assert waiting() == []
    saved_lists.change_top(db, top, {"load_new_albums": True})
    album_top_updates.note_changed_albums(db, music.id, [3, 2])
    album_top_updates.note_changed_albums(db, music.id, [7])
    assert waiting() == [[2, 3, 7]]
    album_top_updates.note_changed_albums(db, music.id, range(1000, 1000 + album_top_updates._ALBUMS_PER_JOB - 2))
    assert waiting() == [None], "too many to name: every top is looked through"
    album_top_updates.note_changed_albums(db, music.id, [9])
    assert waiting() == [None]
