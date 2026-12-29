"""Playlists and Album Tops against real Postgres (migrations 0790 to 0792): a playlist file's songs are found wherever the
library keeps them, each is saved once in the file's order, and an account sees only its own lists. Each test owns
its account and library. All songs are made up."""
from __future__ import annotations

from pathlib import Path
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


def albums_of(db, saved) -> list[int]:
    return [row["album_id"] for row in db.execute(
        """select tracks.album_id from app.saved_list_items items join library.local_tracks tracks on tracks.id = items.track_id
           where items.list_id = %s order by items.position""", (saved["id"],))]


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
    assert len(preview["listed"][PLAYLIST]) == preview["songs"]
    assert len(preview["listed"][ALBUM_TOP]) == preview["albums"]
    named = db.execute("""select tracks.title from app.playlist_imports kept, unnest(kept.track_ids) with ordinality as sent(id, number)
                          join library.local_tracks tracks on tracks.id = sent.id
                          where kept.ref::text = %s order by sent.number""", (preview["ref"],)).fetchall()
    assert [song["title"] for song in preview["listed"][PLAYLIST]] == [row["title"] for row in named]
    assert (preview["kind"], preview["title"]) == (PLAYLIST, "Mine")
    saved = imported(db, music, preview, PLAYLIST)
    assert songs(db, saved) == [bloom[1], dawn[0], letters[1]]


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
    """Owner, 2026-12-29: an album of .opus files, listed twice, read as twice as many songs, with no reason."""
    preview = read(db, music, entry(f"{ROOT}\\Orlo\\Static Bloom\\02 Rooftops.flac"),
                   entry("Music\\Kest\\Dusk\\01 Low.opus", "Kest", "Dusk", "Low"),
                   entry("D:\\New\\Dusk\\01 Low.opus", "Kest", "Dusk", "Low"), entry("X:\\gone.mp3", "Kest", "Dusk", "High"))
    assert preview["missing_names"] == ["Kest - Low (.opus files are not supported yet)", "Kest - High"]
    assert (preview["songs"], preview["missing"], preview["repeated"]) == (1, 2, 1)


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
    assert before == {"ref": top["ref"], "title": "Best of", "count": 1, "changed": renamed["changed"]}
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
    db.execute((Path(__file__).parents[2] / "migrations/postgres/0792_album_top_playing_time.sql").read_text("utf-8"))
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


def test_the_file_name_lookup_reads_its_index_alone(db, music):
    db.execute("set local enable_seqscan = off")
    db.execute("set local enable_bitmapscan = off")
    plan = "\n".join(row["QUERY PLAN"] for row in db.execute(
        r"""explain select track_id, private_path from library.local_track_files
            where lower(btrim(regexp_replace(coalesce(private_path, ''), '^.*[\\/]', ''))) = any(%s)
              and scan_cache_stale is false""", (["a", "b"],)))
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
    assert gallery.load_saved_list_occurrences(db, context, view_state, saved["id"], after=0) is None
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
    first, after = gallery.load_saved_list_occurrences(db, context, view_state, saved["id"], after=0)
    rest, end = gallery.load_saved_list_occurrences(db, context, view_state, saved["id"], after=after)
    assert [row["album_id"] for row in first + rest] == albums_of(db, saved) and len(first) == 2 and end is None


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
    # Once for its last position and once for what it holds.
    assert reads() - before <= 2
    assert first == (len(everything) if kind == PLAYLIST else len(music.albums))
    assert saved_lists.add_songs(db, saved, everything) == 0 and stored(db, music, saved)[0] == first
