"""The copy-link pairing (``copy_folder_links._copies_among``) on a throwaway database.

The pairing lists a batch's songs with the tracks of its source albums and matches them inside a window, with no
join. These tests hold it to the join it replaced (which tracks hold a song within 2 seconds), and hold the batch
statement to bounded work: whatever join methods the planner picks, and however large the library around it.
"""
from __future__ import annotations

import json

import psycopg
import pytest

from music_app.services import copy_folder_links as links
from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import scanned_table_rows
from tests.py.test_library_route_scanned_rows_postgres import published_library  # noqa: F401
from tests.py.test_musicbrainz_artist_migration_postgres import _dedicated_database_urls_or_skip

_LIBRARY_SQL = """select library.libraries.id from app.bootstrap_owners join library.libraries
                    on library.libraries.owner_account_id = app.bootstrap_owners.account_id
                  where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'"""
_PAIR_COLUMNS = "id, album_id, title_identity, track_number, disc, duration_seconds"


def _joined(tracks: str, album_ids_sql: str) -> str:
    """The pairing as the plain join the window replaced: the reference for which rows it must return."""
    given = links._GIVEN_TRACKS.replace("%(album_ids)s::bigint[]", album_ids_sql)
    return f"""
      select distinct other.id, other.album_id, song.title_identity, song.track_number, song.disc,
        song.duration_seconds
      from (select distinct title_identity, track_number, disc, duration_seconds from {tracks}
            where track_number is not null and title_identity <> '' and duration_seconds > 0) song
      join ({given}) other
        on other.title_identity = song.title_identity and other.track_number = song.track_number
       and other.disc = song.disc
       and other.duration_seconds between song.duration_seconds - 2 and song.duration_seconds + 2"""


@pytest.fixture
def database(monkeypatch):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.autocommit = True
        yield connection, connection.execute(_LIBRARY_SQL).fetchone()["id"]


# Tracks of the source album as (key, title, disc, number, seconds), and whether each holds a song below.
_EDGE_TRACKS = [
    ("same", "Edge Song", 1, 1, "100.000", True),
    ("two-under", "Edge Song", 1, 1, "98.000", True),
    ("past-two-under", "Edge Song", 1, 1, "97.999", False),
    ("two-over", "Edge Song", 1, 1, "102.000", True),
    ("past-two-over", "Edge Song", 1, 1, "102.001", False),
    ("no-length", "Edge Song", 1, 1, None, False),
    ("no-number", "Edge Song", 1, None, "100.000", False),
    ("other-number", "Edge Song", 1, 2, "100.000", False),
    ("other-disc", "Edge Song", 2, 1, "100.000", False),
    ("disc-zero", "Edge Song", 0, 1, "100.000", True),
    ("no-disc", "Edge Song", None, 1, "100.000", True),
    ("other-title", "Edge Tune", 1, 1, "100.000", False),
    ("zero-length", "Short Song", 1, 3, "0.000", True),
    ("short-two-over", "Short Song", 1, 3, "3.500", True),
    ("short-past-two-over", "Short Song", 1, 3, "3.501", False),
]
# The songs looked for: the last three have no place or no length and are never paired.
_EDGE_SONGS = [("Edge Song", 1, 1, "100.000"), ("Edge Song", 1, 1, "100.000"), ("Short Song", 3, 1, "1.500"),
               ("Edge Song", 1, 1, "0.000"), ("Edge Song", None, 1, "100.000"), ("", 1, 1, "100.000")]


def test_live_the_window_pairs_exactly_the_tracks_the_join_paired_at_every_edge(database):
    connection, library_id = database
    artist_id = connection.execute(
        "insert into library.local_artists (library_id, artist_key, name, metadata)"
        " values (%s, 'edge-artist', 'Edge Performer', '{}'::jsonb) returning id", (library_id,)).fetchone()["id"]
    album_id = connection.execute(
        "insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
        " values (%s, %s, 'edge-album', 'Edge Record', 2001, '{}'::jsonb) returning id",
        (library_id, artist_id)).fetchone()["id"]
    for key, title, disc, number, seconds, _held in _EDGE_TRACKS:
        connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, duration_seconds, metadata) values (%s, %s, %s, %s, %s, %s, %s, %s::numeric, '{}'::jsonb)",
            (library_id, album_id, artist_id, key, title, disc, number, seconds))
    songs = " union all ".join(
        "select library.duplicate_identity_text(%s::text) as title_identity, %s::integer as track_number,"
        " %s::integer as disc, %s::numeric as duration_seconds" for _song in _EDGE_SONGS)
    song_values = [value for song in _EDGE_SONGS for value in song]

    def pairs(pairing):
        sql = (f"with songs as materialized ({songs}) select tracks.track_key, pairs.duration_seconds"
               f" from ({pairing('songs', '%s::bigint[]')}) pairs"
               " join library.local_tracks tracks on tracks.id = pairs.id")
        return sorted((row["track_key"], str(row["duration_seconds"]))
                      for row in connection.execute(sql, [*song_values, [album_id]]).fetchall())

    expected = sorted((key, "1.500" if title == "Short Song" else "100.000")
                      for key, title, _disc, _number, _seconds, held in _EDGE_TRACKS if held)
    held = "(" + links._GIVEN_TRACKS.replace("%(album_ids)s", "%s") + ")"
    assert pairs(lambda songs, _album_ids_sql: links._copies_among(songs, held)) == expected
    assert pairs(_joined) == expected


# One library: albums ``first``..``last``. With ``related``, every third album is by one artist (2,000 of 6,001),
# every sixth is titled alike, and every fifteenth is a single loose track, which makes that artist's every album a
# source of its batch. Without, the albums share no artist or title with those: only the songs every album holds
# (track 1 and track 2, same titles, numbers and lengths).
def _seed(connection, library_id, first, last, *, related):
    artist = ("case when n %% 3 = 0 then 0 else 1 + n %% 800 end" if related else "1000 + n %% 800")
    title = ("case when n %% 6 = 0 then 'Greatest Hits' else 'Record ' || n end" if related else "'Further Record ' || n")
    loose = "n %% 15 = 0" if related else "false"
    connection.execute(f"""
        with numbered as (
          select n, {artist} as artist_number, {title} as title, {loose} as loose from generate_series(%(first)s::int, %(last)s::int) n
        ), new_artists as (
          insert into library.local_artists (library_id, artist_key, name, metadata)
          select distinct %(library_id)s::bigint, 'p-artist-' || artist_number, 'Performer ' || artist_number, '{{}}'::jsonb
          from numbered
          on conflict do nothing
          returning id, artist_key
        ), albums as (
          insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)
          select %(library_id)s::bigint, new_artists.id, 'p-album-' || numbered.n, numbered.title, 1990 + numbered.n %% 30,
            jsonb_build_object('edition', 'e' || numbered.n, 'loose', numbered.loose)
          from numbered join new_artists on new_artists.artist_key = 'p-artist-' || numbered.artist_number
          order by numbered.n
          returning id, artist_id, album_key, (metadata ->> 'loose')::boolean as loose
        ), tracks as (
          insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number, track_number,
                                            duration_seconds, metadata)
          select %(library_id)s::bigint, albums.id, albums.artist_id, albums.album_key || '-' || t,
            case t when 1 then 'Intro' when 2 then 'Untitled' else 'Song ' || albums.album_key || ' ' || t end,
            1, t, case t when 1 then 60 when 2 then 120 + substr(albums.album_key, 9)::int %% 5 else 200 + t end,
            jsonb_build_object('loose', albums.loose)
          from albums
          cross join lateral generate_series(1, case when albums.loose then 1 else 8 end) t
          returning id, track_key, (metadata ->> 'loose')::boolean as loose
        )
        insert into library.local_track_files (track_id, private_path, relative_path, metadata)
        select tracks.id, '/m/' || split_part(tracks.track_key, '-', 3) || '/' || tracks.track_key || '.flac',
          split_part(tracks.track_key, '-', 3) || '/' || tracks.track_key || '.flac',
          case when tracks.loose
            then jsonb_build_object('scan_cache', jsonb_build_object('file_entry',
                   jsonb_build_object('local_album_membership_problem', %(loose_label)s::text)))
            else '{{}}'::jsonb end
        from tracks""", {"library_id": library_id, "first": first, "last": last,
                         "loose_label": links.LOOSE_TRACK_LABEL})
    connection.execute("analyze")


def _batches(connection, library_id):
    ids = [row["id"] for row in connection.execute(
        "select id from library.local_albums where library_id = %s order by id", (library_id,)).fetchall()]
    return [ids[start:start + links.BATCH] for start in range(0, len(ids), links.BATCH)]


def _rows_read(connection, library_id, batch):
    """The table rows one batch of the pass's statement reads; what it writes is rolled back."""
    with connection.transaction(force_rollback=True):
        document = connection.execute("explain (analyze, format json) " + links._LINKS_SQL,
                                      {"library_id": library_id, "album_ids": batch}).fetchone()
    document = next(iter(document.values()))
    return scanned_table_rows((json.loads(document) if isinstance(document, str) else document)[0]["Plan"])


GROWTH_ROWS = 25
WORST_PLAN_SECONDS = 20


def test_live_a_copy_link_batch_is_bounded_by_its_source_albums_whatever_the_planner_and_the_library(database):
    connection, library_id = database
    _seed(connection, library_id, 1, 6001, related=True)
    batches = _batches(connection, library_id)
    assert len(batches) == 13
    batch = batches[4]
    artist_albums = [row["id"] for row in connection.execute(
        "select albums.id from library.local_albums albums join library.local_artists artists"
        " on artists.id = albums.artist_id where artists.artist_key = 'p-artist-0'").fetchall()]
    assert len(artist_albums) == 2000
    loose_in_batch = connection.execute(
        "select count(*) as loose from library.local_albums where id = any(%s) and artist_id ="
        " (select id from library.local_artists where artist_key = 'p-artist-0')"
        " and (metadata ->> 'loose')::boolean", (batch,)).fetchone()["loose"]
    assert loose_in_batch >= 30, "The batch must hold loose tracks of the 2,000-album artist: they make it a source."

    # The window returns the rows the join returned, on the batch's songs against the artist's every album.
    songs = "songs as materialized (" + links._GIVEN_TRACKS.replace("%(album_ids)s", "%(batch)s") + ")"
    difference = connection.execute(
        f"""with {songs}, joined as materialized ({_joined('songs', '%(sources)s::bigint[]')}),
                 held as materialized ({links._GIVEN_TRACKS.replace('%(album_ids)s', '%(sources)s')}),
                 windowed as materialized ({links._copies_among('songs', 'held')})
            select (select count(*) from windowed) as pairs,
              (select count(*) from (select {_PAIR_COLUMNS} from joined except
                                     select {_PAIR_COLUMNS} from windowed) lost) as only_joined,
              (select count(*) from (select {_PAIR_COLUMNS} from windowed except
                                     select {_PAIR_COLUMNS} from joined) added) as only_windowed""",
        {"batch": batch, "sources": artist_albums}).fetchone()
    assert difference["pairs"] > 2000 and (difference["only_joined"], difference["only_windowed"]) == (0, 0)

    # The planner's worst choice: with hash and merge joins off, every join in the statement is a nested loop.
    # A pairing written as a join then compares every song of the batch with every track of its source albums
    # (some 2,000 songs with some 16,000 tracks here) and does not return; the window has no join to choose.
    # The settings are this transaction's alone, to stand in for a row estimate that is wrong in production.
    try:
        with connection.transaction(force_rollback=True):
            connection.execute("set local enable_hashjoin = off")
            connection.execute("set local enable_mergejoin = off")
            connection.execute(f"set local statement_timeout = '{WORST_PLAN_SECONDS}s'")
            connection.execute(links._LINKS_SQL, {"library_id": library_id, "album_ids": batch})
    except psycopg.errors.QueryCanceled:
        pytest.fail(f"A copy-link batch did not finish in {WORST_PLAN_SECONDS} s when the planner may only loop.")

    # Rows read per batch stay flat when 3,000 albums of other artists and titles, holding the same songs, are added.
    before = [_rows_read(connection, library_id, each) for each in batches[:12]]
    _seed(connection, library_id, 6002, 9001, related=False)
    assert _batches(connection, library_id)[:12] == batches[:12]
    after = [_rows_read(connection, library_id, each) for each in batches[:12]]
    print("copy-link batches, rows read at 6,001 and 9,001 albums:", before, after)
    grown = [(index, small, large) for index, (small, large) in enumerate(zip(before, after))
             if large - small > GROWTH_ROWS]
    assert not grown, f"Batches read more rows in a larger library (batch, before, after): {grown}"


def _work(node):
    """What every node of a plan did: the rows it read or produced over all its loops, and those loops."""
    loops = node.get("Actual Loops", 0)
    rows = loops * sum(node.get(key, 0) for key in (
        "Actual Rows", "Rows Removed by Filter", "Rows Removed by Join Filter", "Rows Removed by Index Recheck"))
    for child in node.get("Plans", ()):
        child_rows, child_loops = _work(child)
        rows, loops = rows + child_rows, loops + child_loops
    return rows, loops


def test_live_a_journal_replay_batch_does_the_same_work_in_a_library_three_times_as_large(
        published_library, monkeypatch):  # noqa: F811
    """A first scan and a journal replay publish every album, 250 at a time, and in a generated library every album
    holds the same songs at the same places and lengths. A batch that met every holder of its songs grew with the
    library, and the replay with its square (10,000 albums of 16 tracks did not end in 25 minutes). The replay's own
    statement is measured, on the plan it runs with, as the replay sends it; what the measuring wrote is rolled back.
    The smaller library already holds more albums than one batch and the albums it can link to.
    """
    execute = psycopg.Connection.execute
    batches: list[tuple[float, float]] = []

    def measured(self, query, params=None, *args, **kwargs):
        if links.COPY_LINK_CTES in str(query) and len(params["copy_album_ids"]) >= 200:
            with self.transaction(force_rollback=True):
                # Ends a batch that would run for minutes; the counts below are what the test holds.
                execute(self, "set local statement_timeout = '120s'")
                try:
                    document = execute(self, "explain (analyze, timing off, format json) " + query, params).fetchone()
                except psycopg.errors.QueryCanceled:
                    pytest.fail(f"Replay batch {len(batches) + 1} did not end in 120 seconds.")
            document = next(iter(document.values()))
            batches.append(_work((json.loads(document) if isinstance(document, str) else document)[0]["Plan"]))
        return execute(self, query, params, *args, **kwargs)

    def largest(albums):
        batches.clear()
        with monkeypatch.context() as patch:
            patch.setattr(psycopg.Connection, "execute", measured)
            published_library(albums, tracks_per_album=4)
        assert len(batches) == albums // 250, batches
        return max(rows for rows, _loops in batches), max(loops for _rows, loops in batches)

    (small_rows, small_loops), (large_rows, large_loops) = largest(1000), largest(3000)
    print(f"largest replay batch at 1,000 and 3,000 albums: rows {small_rows:.0f}, {large_rows:.0f}; "
          f"loops {small_loops:.0f}, {large_loops:.0f}")
    assert large_rows <= small_rows * 1.25, f"A replay batch produced {small_rows:.0f}, then {large_rows:.0f} rows."
    assert large_loops <= small_loops * 1.25, f"A replay batch ran {small_loops:.0f}, then {large_loops:.0f} loops."
