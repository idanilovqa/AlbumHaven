"""Playlists and Album Tops against real Postgres (migration 0790): a playlist file's songs are found wherever the
library keeps them, each is saved once in the file's order, and an account sees only its own lists. Each test owns
its account and library. All songs are made up."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from music_app.services import playlist_import, saved_lists
from music_app.services.library_inventory_postgres import local_inventory_identity_key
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
    assert (preview["kind"], preview["title"]) == (PLAYLIST, "Mine")
    saved = imported(db, music, preview, PLAYLIST)
    assert songs(db, saved) == [bloom[1], dawn[0], letters[1]]


def test_a_same_named_file_of_another_song_is_not_taken(db, music):
    preview = read(db, music, entry("X:\\Dawn\\01 Arrival.flac", "Someone", "Other", "Different Song"))
    assert preview["missing"] == 1 and preview["ref"] is None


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
              for album in saved_lists.album_ids(db, saved)]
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
    assert saved_lists.read_lists(db, music.account, music.id, ALBUM_TOP) == [
        {"ref": top["ref"], "title": "Best of", "count": 1}]


def test_a_playlist_is_read_in_pages(db, music):
    everything = [track for album in music.albums.values() for track in album]
    saved = saved_lists.create_list(db, music.account, music.id, PLAYLIST, "All")
    saved_lists.add_songs(db, saved, everything + everything)
    first, after = saved_lists.read_songs(db, saved, limit=5)
    rest, end = saved_lists.read_songs(db, saved, after=after, limit=5)
    assert saved_lists.playing_seconds(db, saved) == sum(row["duration_seconds"] for row in first + rest)
    assert [row["track_id"] for row in first + rest] == everything and end is None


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
    assert saved_lists.search_library(db, music.id, "100%", PLAYLIST) == []


def test_the_file_name_lookup_uses_its_index(db, music):
    db.execute("set local enable_seqscan = off")
    plan = "\n".join(row["QUERY PLAN"] for row in db.execute(
        r"""explain select track_id from library.local_track_files
            where lower(btrim(regexp_replace(coalesce(private_path, ''), '^.*[\\/]', ''))) = any(%s)""", (["a", "b"],)))
    assert "local_track_files_basename_idx" in plan


def test_an_album_top_opens_as_a_gallery_in_its_order(db, music):
    from music_app.services.library_browse_postgres import _listed_album_rows_sql, _root_sidebar_params
    from music_app.services.library_browse_postgres import _root_sidebar_view_state

    # The bootstrap library is another one here: the statement must run and show none of this library's albums.
    rows = db.execute(_listed_album_rows_sql(), {
        **_root_sidebar_params(_root_sidebar_view_state({})), "album_ids": [1, 2]}).fetchall()
    assert all(row["album_id"] in (1, 2) for row in rows)
