"""Playlists and Album Tops against real Postgres (migrations 0790 to 0793): a playlist file's songs are found wherever the
library keeps them, each is saved once in the file's order, and an account sees only its own lists. Each test owns
its account and library. All songs are made up."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.services import album_top_updates, playlist_import, saved_lists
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


def test_settings_that_are_not_sent_stay(db, music):
    top = top_of(db, music, order="year", show_positions=False)
    saved_lists.change_top(db, top, {"load_new_albums": True})
    kept = saved_lists.find_list(db, music.account, music.id, ALBUM_TOP, top["ref"])
    assert (kept["album_order"], kept["show_positions"], kept["load_new_albums"]) == ("year", False, True)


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


def test_changed_albums_wait_in_one_job_and_only_for_a_top_that_needs_them(db, music, monkeypatch):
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
    monkeypatch.setattr(album_top_updates, "_ALBUMS_PER_JOB", 3)
    album_top_updates.note_changed_albums(db, music.id, [8])
    assert waiting() == [None], "too many to name: every top is looked through"
    album_top_updates.note_changed_albums(db, music.id, [9])
    assert waiting() == [None]
