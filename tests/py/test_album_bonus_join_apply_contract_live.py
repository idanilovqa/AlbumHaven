"""Size contract of the separation pass's bonus-only join step (album_bonus_join_apply.apply_bonus_joins) on real
isolated PostgreSQL: one join and twenty, in a small and a large library. Its statements do not grow with the
joins or the library, and the rows Postgres reads grow with the joins applied only, never with the library or
the decisions it has stored (every other album holds one)."""
from __future__ import annotations

import os
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from music_app.services.album_bonus_join_apply import apply_bonus_joins
from music_app.services.album_bonus_joins import songs_signature
from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import CountingConnection, OperationCounts, largest_reads
from tests.py.test_album_bonus_join_apply_live import _listed, _songs

SMALL, LARGE = 20, 4000
# The move updates the stored tally of the artists whose albums changed (0369), and that tally reads the artist's own
# albums. The other albums therefore belong to artists of an ordinary size; the case of a large artist is its own.
ALBUMS_AN_ARTIST = 10
LARGE_ARTIST = 130


def _library(connection, *, pairs: int, others: int, other_artists: int = 0, own: int = 0):
    """`pairs` bonus albums (2 songs) each decided joined to a main album (3 songs) of one artist, among `others`
    albums of one song, of the same artist or spread over `other_artists` more (the first `own` of
    them stay with the artist of the pairs); the ids of the bonus albums."""
    token = "bonus-contract-" + uuid4().hex
    library_id = connection.execute("""select libraries.id from app.bootstrap_owners owners
        join library.libraries libraries on libraries.owner_account_id=owners.account_id
        where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
          and libraries.library_kind='local'""").fetchone()["id"]
    artist_id = connection.execute("""insert into library.local_artists (library_id,artist_key,name)
        values(%s,%s,'Vessel Choir') returning id""", (library_id, token)).fetchone()["id"]
    crowd = [row["id"] for row in connection.execute("""insert into library.local_artists (library_id,artist_key,name)
        select %s, %s || ' ' || n, 'Crowd ' || n from generate_series(1, %s) n returning id""",
        (library_id, token, other_artists)).fetchall()] or [artist_id]
    connection.execute("""
        with albums as (
          insert into library.local_albums (library_id, artist_id, album_key, title)
          select %(library_id)s, case when n <= %(own)s then %(artist_id)s::bigint
                      else (%(crowd)s::bigint[])[n %% cardinality(%(crowd)s::bigint[]) + 1] end,
                 %(token)s || '::other ' || n, 'Other ' || n
          from generate_series(1, %(others)s) n returning id, artist_id
        )
        insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,
                                          track_number, duration_seconds)
        select %(library_id)s, albums.id, albums.artist_id, %(token)s || '-' || albums.id, 'Song', 1, 1, 180
        from albums""", {"library_id": library_id, "crowd": crowd, "own": own, "artist_id": artist_id,
                             "token": token, "others": others})
    # A stored decision for every other album too, as bonus album of its neighbour: the step reads the records of
    # its own albums by key, whatever the library has stored.
    connection.execute("""
        insert into library.album_bonus_joins (library_id, bonus_album_key, state, reason, main_album_key,
                                               bonus_track_ids, bonus_signature, main_signature)
        select %(library_id)s, %(token)s || '::other ' || n, 'apart', 'songs_overlap',
               %(token)s || '::other ' || (n %% %(others)s + 1), '{}', '', ''
        from generate_series(1, %(others)s) n""", {"library_id": library_id, "token": token, "others": others})
    bonus_ids = []
    for index in range(pairs):
        ids = {}
        for name, count in ((f"Solenium {index}", 3), (f"Solenium {index} Extras", 2)):
            album_id = connection.execute("""insert into library.local_albums (library_id,artist_id,album_key,title)
                values(%s,%s,%s,%s) returning id""",
                (library_id, artist_id, f"{token}::{name.casefold()}", name)).fetchone()["id"]
            tracks = [connection.execute("""insert into library.local_tracks
                (library_id,album_id,artist_id,track_key,title,disc_number,track_number,duration_seconds)
                values(%s,%s,%s,%s,%s,1,%s,200) returning id""",
                (library_id, album_id, artist_id, f"{token}-{name}-{number}", f"{name} {number}", number)
            ).fetchone()["id"] for number in range(1, count + 1)]
            ids[count] = (album_id, f"{token}::{name.casefold()}", tracks)
        (_main_id, main_key, main_tracks), (bonus_id, bonus_key, bonus_tracks) = ids[3], ids[2]
        connection.execute("""insert into library.album_bonus_joins (library_id, bonus_album_key, state,
              main_album_key, release_mbid, bonus_track_ids, bonus_signature, main_signature)
            values (%s, %s, 'joined', %s, gen_random_uuid(), %s, %s, %s)""",
            (library_id, bonus_key, main_key, bonus_tracks, songs_signature(_songs(connection, bonus_tracks)),
             songs_signature(_songs(connection, main_tracks))))
        bonus_ids.append(bonus_id)
    connection.execute("analyze library.local_albums")
    connection.execute("analyze library.local_tracks")
    connection.execute("analyze library.album_bonus_joins")
    return library_id, bonus_ids


def _measure(setup_url, *, pairs: int, others: int, own: int = 0) -> OperationCounts:
    counts = OperationCounts()
    with isolatedPostgres._connect(setup_url) as connection:
        library_id, bonus_ids = _library(
            connection, pairs=pairs, others=own + others, other_artists=others // ALBUMS_AN_ARTIST, own=own)
        changed = apply_bonus_joins(CountingConnection(connection, counts, scan_rows=True), library_id, bonus_ids)
        assert changed, "the joins moved their songs"
        connection.rollback()
    return counts


@pytest.fixture
def setup_url():
    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    return setup_url


def test_live_the_bonus_join_step_reads_by_key_whatever_the_joins_or_the_library(setup_url, capsys):
    one_small = _measure(setup_url, pairs=1, others=SMALL)
    one_large = _measure(setup_url, pairs=1, others=LARGE)
    many_large = _measure(setup_url, pairs=20, others=LARGE)
    with capsys.disabled():
        for label, counts in (("1 join, small", one_small), ("1 join, large", one_large),
                              ("20 joins, large", many_large)):
            print(f"\n{label}: {counts.sql_statements} statements, {counts.scanned_rows} rows read;"
                  f" {largest_reads(counts)}")

    # The read, the main albums' own songs, the move, the joined records and the Log History lines: one statement each.
    assert one_small.sql_statements == one_large.sql_statements == many_large.sql_statements <= 5
    assert one_large.scanned_rows <= one_small.scanned_rows + 20, largest_reads(one_large)
    assert many_large.scanned_rows <= 20 * one_large.scanned_rows, largest_reads(many_large)
    assert one_large.scanned_rows < LARGE / 4, "a keyed read: nothing like the library's rows"


COVERS = ("/covers/solenium/front.jpg", "/covers/solenium extras/front.jpg")


def _chosen_covers(connection, library_id, bonus_id):
    """Both albums of the join get a cover chosen in the app: two files, two pictures by their folders' stored
    listings. Returns the main album's key."""
    import base64

    keys = connection.execute(
        "select joins.main_album_key, joins.bonus_album_key from library.album_bonus_joins joins"
        " join library.local_albums bonus on bonus.library_id = joins.library_id"
        " and bonus.album_key = joins.bonus_album_key where bonus.id = %s", (bonus_id,)).fetchone()
    for key, path, shade in zip((keys["main_album_key"], keys["bonus_album_key"]), COVERS, (40, 200)):
        connection.execute(
            "update library.local_albums set cover_path = %s, metadata = metadata || %s"
            " where library_id = %s and album_key = %s",
            (path, Jsonb({"cover_selection_origin": "user", "cover_selection_provenance": "explicit"}),
             library_id, key))
        _listed(connection, library_id, path,
                "v1:600:600:" + base64.b64encode(bytes([shade]) * 768).decode("ascii"))
    return keys["main_album_key"]


def test_live_a_join_of_two_albums_with_different_covers_chosen_in_the_app_runs_no_statement_more(setup_url, capsys):
    """The two covers and their folders' listings come with the step's own read, and the joined album's selection
    is written by the statement that records the join."""
    plain = _measure(setup_url, pairs=1, others=SMALL)
    counts = OperationCounts()
    with isolatedPostgres._connect(setup_url) as connection:
        library_id, bonus_ids = _library(connection, pairs=1, others=SMALL, other_artists=SMALL // ALBUMS_AN_ARTIST)
        main_key = _chosen_covers(connection, library_id, bonus_ids[0])
        assert apply_bonus_joins(CountingConnection(connection, counts, scan_rows=True), library_id, bonus_ids)
        shown = connection.execute(
            "select metadata -> 'selected_covers' as covers from library.local_albums"
            " where library_id = %s and album_key = %s", (library_id, main_key)).fetchone()["covers"]
        assert [cover["path"] for cover in shown] == list(COVERS), "the joined album shows both, its own first"
        connection.rollback()
    with capsys.disabled():
        print(f"\n1 join, two chosen covers: {counts.sql_statements} statements, {counts.scanned_rows} rows read;"
              f" {largest_reads(counts)}")
    assert counts.sql_statements == plain.sql_statements <= 5


def test_live_a_join_for_an_artist_of_130_albums_reads_no_more_in_a_large_library(setup_url, capsys):
    """The joined album's artist holds 130 albums in both libraries, as the largest artists of a real one do. The
    tally reads each of them, so this join reads more than one of a small artist, and still nothing that grows
    with the library."""
    own = LARGE_ARTIST - 2  # beside the joined pair
    small = _measure(setup_url, pairs=1, others=SMALL, own=own)
    large = _measure(setup_url, pairs=1, others=LARGE, own=own)
    with capsys.disabled():
        for label, counts in (("small", small), ("large", large)):
            print(f"\nartist of 130, {label} library: {counts.scanned_rows} rows read; {largest_reads(counts)}")
    assert large.sql_statements == small.sql_statements
    assert large.scanned_rows <= small.scanned_rows + 20, largest_reads(large)


def _measured(connection, library_id, album_ids) -> tuple[OperationCounts, tuple[str, ...]]:
    counts = OperationCounts()
    changed = apply_bonus_joins(CountingConnection(connection, counts, scan_rows=True), library_id, album_ids)
    return counts, changed


def _main_albums(connection, library_id, bonus_ids):
    return [dict(row) for row in connection.execute("""
        select main.id, main.album_key, joins.bonus_track_ids from library.local_albums bonus
        join library.album_bonus_joins joins on joins.library_id = bonus.library_id and joins.bonus_album_key = bonus.album_key
        join library.local_albums main on main.library_id = joins.library_id and main.album_key = joins.main_album_key
        where bonus.library_id = %s and bonus.id = any(%s) order by main.id""", (library_id, bonus_ids)).fetchall()]


def test_live_a_standing_join_costs_a_save_one_read_and_a_renamed_album_takes_its_discs_by_key(setup_url, capsys):
    """What a save of an album pays. Without a join: nothing here, the save asks for the records only when its read
    names a join (own_bonus_joins). With a standing one: the one read it always made. Renamed: a fixed number of
    statements, for one album or twenty, that read no more in a large library."""
    measured = {}
    for label, pairs, others in (("small", 1, SMALL), ("large", 1, LARGE), ("twenty", 20, LARGE)):
        with isolatedPostgres._connect(setup_url) as connection:
            library_id, bonus_ids = _library(connection, pairs=pairs, others=others, other_artists=others // ALBUMS_AN_ARTIST)
            mains = _main_albums(connection, library_id, bonus_ids)
            apply_bonus_joins(connection, library_id, bonus_ids)
            standing, unchanged = _measured(connection, library_id, [main["id"] for main in mains])
            assert unchanged == ()
            # An album whose files are all gone is no album its join follows to.
            connection.execute("""insert into library.local_track_files (track_id, private_path, metadata)
                select id, 'C:/Music/' || track_key || '.flac', '{"scan_cache": {"stale": false}}'::jsonb
                from library.local_tracks where album_id = any(%s)""", ([main["id"] for main in mains],))
            targets = []
            for main in mains:
                target = connection.execute("""insert into library.local_albums (library_id, artist_id, album_key, title)
                    select library_id, artist_id, album_key || ' harbour', title || ' Harbour' from library.local_albums
                    where id = %s returning id""", (main["id"],)).fetchone()["id"]
                connection.execute("update library.local_tracks set album_id = %s where album_id = %s and id <> all(%s)",
                                   (target, main["id"], main["bonus_track_ids"]))
                targets.append(target)
            renamed, changed = _measured(connection, library_id, [*targets, *(main["id"] for main in mains)])
            assert {main["album_key"] + " harbour" for main in mains} <= set(changed)
            assert connection.execute("select count(*) as count from library.local_tracks where album_id = any(%s)",
                                      (targets,)).fetchone()["count"] == 5 * pairs, "each with its two bonus songs"
            measured[label] = (standing, renamed)
            connection.rollback()
    with capsys.disabled():
        for label, pair in measured.items():
            for name, counts in zip(("standing", "renamed"), pair):
                print(f"\n{label}, {name}: {counts.sql_statements} statements, {counts.scanned_rows} rows read;"
                      f" {largest_reads(counts)}")
    small, large, twenty = measured["small"], measured["large"], measured["twenty"]
    assert {counts.sql_statements for counts, _renamed in measured.values()} == {1}
    assert small[1].sql_statements == large[1].sql_statements == twenty[1].sql_statements <= 6
    for one, other in zip(small, large):
        assert other.scanned_rows <= one.scanned_rows + 20, largest_reads(other)
    assert twenty[1].scanned_rows <= 20 * large[1].scanned_rows, largest_reads(twenty[1])
