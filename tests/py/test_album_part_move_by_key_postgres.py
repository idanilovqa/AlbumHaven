"""library.move_album_part_tracks (0772) on real isolated PostgreSQL: it does what 0464's did, and reads the tracks
and albums it is given by key, in a library of any size and with or without statistics. The album separation pass
is measured with it: before, no test counted the rows that pass reads."""
from __future__ import annotations

import os
import re
from pathlib import Path
from uuid import uuid4

import pytest
from psycopg.errors import CheckViolation

from music_app.services.album_bonus_join_apply import apply_bonus_joins
from music_app.services.album_separation_postgres import refresh_album_separation_parts
from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import CountingConnection, OperationCounts, largest_reads
from tests.py.test_album_bonus_join_apply_contract_live import _library
from tests.py.test_album_separation_postgres import OFF, _separating_albums

SMALL, LARGE = 20, 4000
MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations/postgres"
MOVE = "select library.{name}(%s, %s::bigint[], %s::text[]) as key"


@pytest.fixture
def setup_url():
    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    return setup_url


def _earlier_function(connection) -> str:
    """0464's own definition under another name, in this transaction only."""
    text = (MIGRATIONS / "0464_queue_album_separation.sql").read_text(encoding="utf-8")
    definition = re.search(r"create or replace function library\.move_album_part_tracks\(.*?\n\$\$;", text, re.DOTALL)
    connection.execute(definition.group(0).replace("move_album_part_tracks", "move_album_part_tracks_0464"))
    return "move_album_part_tracks_0464"


def _families(connection):
    """Albums and tracks for every way a track moves; returns the library, the token, and the moves to make."""
    token = "move-" + uuid4().hex
    library_id = connection.execute("""select libraries.id from app.bootstrap_owners owners
        join library.libraries libraries on libraries.owner_account_id=owners.account_id
        where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
          and libraries.library_kind='local'""").fetchone()["id"]
    other_library = connection.execute("""insert into library.libraries (owner_account_id, name, library_kind)
        select owner_account_id, %s, 'local' from library.libraries where id = %s returning id""",
        (token, library_id)).fetchone()["id"]
    artists = [connection.execute("""insert into library.local_artists (library_id,artist_key,name)
        values(%s,%s,%s) returning id""", (library_id, f"{token}-{name}", name)).fetchone()["id"]
        for name in ("Corvane", "Tessaly", "Ondine")]
    tracks = {}

    def album(name, artist_id, songs, library=library_id):
        album_id = connection.execute("""insert into library.local_albums
            (library_id,artist_id,album_key,title,release_year,metadata)
            values(%s,%s,%s,%s,1994,'{"kept": "yes"}') returning id""",
            (library, artist_id, f"{token}::{name}", name)).fetchone()["id"]
        for song in songs:
            tracks[song] = connection.execute("""insert into library.local_tracks
                (library_id,album_id,artist_id,track_key,title,disc_number,track_number)
                values(%s,%s,%s,%s,%s,1,1) returning id""",
                (library, album_id, artist_id, f"{token}-{song}", song)).fetchone()["id"]
        return album_id

    album("split", artists[0], ["to a new part", "to a held part", "stays"])
    album("split::part::held", artists[0], ["held"])
    album("joined", artists[1], ["kept"])
    album("joined::part::gone", artists[1], ["comes back"])
    album("nameless", None, ["nameless song", "nameless rest"])
    album("untouched", artists[2], ["already there"])
    album("elsewhere", None, ["other library"], library=other_library)
    # The release the exceptions name, and one exception per moved and unmoved track.
    release = connection.execute("""insert into integration.musicbrainz_releases (mbid, title, refreshed_at)
        values (gen_random_uuid(), 'Lowland Hours', now()) returning mbid""").fetchone()["mbid"]
    for song, name in (("to a new part", "split"), ("stays", "split"), ("comes back", "joined::part::gone")):
        connection.execute("""insert into library.local_album_tag_exceptions (library_id, album_key, field,
              local_track_id, user_value, musicbrainz_value, release_mbid, origin, created_at)
            values (%s, %s, 'title', %s, 'Mine', 'Theirs', %s, 'confirmed_edit', now())""",
            (library_id, f"{token}::{name}", tracks[song], release))
    # One artist's job is running: it is flagged; the other artist gets a new one.
    connection.execute("""insert into ops.metadata_enrichment_jobs (library_id, local_artist_id, target_kind, job_kind,
          reason, state, next_attempt_at, lease_owner, lease_expires_at, created_at, updated_at)
        values (%s, %s, 'artist', 'musicbrainz_album_releases', 'test', 'leased', now(), 'worker-1',
                now() + interval '5 minutes', now(), now())""", (library_id, artists[0]))
    moves = [(tracks[song], f"{token}::{key}") for song, key in (
        ("to a new part", "split::part::new"), ("to a held part", "split::part::held"), ("comes back", "joined"),
        ("nameless song", "nameless::part::new"), ("already there", "untouched"), ("kept", "no such album"),
        ("other library", "untouched"))]
    return library_id, other_library, token, moves


def _state(connection, libraries, token):
    """Everything the move writes, by name: ids of rows it creates differ between two runs."""
    params = {"libraries": list(libraries), "token": token}
    return {name: [tuple(row.values()) for row in connection.execute(query, params).fetchall()] for name, query in {
        "albums": """select replace(albums.album_key, %(token)s, '') as key, artists.name, albums.title,
              albums.release_year, albums.metadata::text as metadata
            from library.local_albums albums left join library.local_artists artists on artists.id = albums.artist_id
            where albums.library_id = any(%(libraries)s) and albums.album_key like %(token)s || '%%' order by 1""",
        "tracks": """select tracks.title, replace(albums.album_key, %(token)s, '') as key
            from library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id
            where tracks.library_id = any(%(libraries)s) and tracks.track_key like %(token)s || '%%' order by 1""",
        "exceptions": """select tracks.title, replace(exceptions.album_key, %(token)s, '') as key
            from library.local_album_tag_exceptions exceptions
            join library.local_tracks tracks on tracks.id = exceptions.local_track_id
            where exceptions.album_key like %(token)s || '%%' order by 1""",
        "jobs": """select coalesce(artists.name, replace(albums.album_key, %(token)s, '')) as target,
              jobs.target_kind, jobs.reason, jobs.state, jobs.compare_again
            from ops.metadata_enrichment_jobs jobs
            left join library.local_artists artists on artists.id = jobs.local_artist_id
            left join library.local_albums albums on albums.id = jobs.local_album_id
            where jobs.job_kind = 'musicbrainz_album_releases'
              and (artists.artist_key like %(token)s || '%%' or albums.album_key like %(token)s || '%%')
            order by 1, 2, 4""",
    }.items()}


def test_the_move_answers_and_writes_what_the_earlier_function_did(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        library_id, other_library, token, moves = _families(connection)
        results = {}
        for name in (_earlier_function(connection), "move_album_part_tracks"):
            with connection.transaction(force_rollback=True):
                keys = sorted(row["key"].replace(token, "") for row in connection.execute(
                    MOVE.format(name=name), (library_id, [move[0] for move in moves], [move[1] for move in moves])
                ).fetchall())
                results[name] = keys, _state(connection, (library_id, other_library), token)
        connection.rollback()

    earlier, now = results.values()
    assert now == earlier
    # And what that is, so the two cannot agree on nothing.
    keys, state = now
    assert keys == ["::joined", "::joined::part::gone", "::nameless", "::nameless::part::new",
                    "::split", "::split::part::held", "::split::part::new"]
    assert dict(state["tracks"]) == {
        "to a new part": "::split::part::new", "to a held part": "::split::part::held", "stays": "::split",
        "held": "::split::part::held", "comes back": "::joined", "kept": "::joined",
        "nameless song": "::nameless::part::new", "nameless rest": "::nameless",
        "already there": "::untouched", "other library": "::elsewhere"}
    assert ("::split::part::new", "Corvane", "split", 1994, '{"kept": "yes"}') in state["albums"]
    assert dict(state["exceptions"]) == {
        "to a new part": "::split::part::new", "stays": "::split", "comes back": "::joined"}
    assert state["jobs"] == [
        ("::nameless", "album", "album_separated", "queued", False),
        ("::nameless::part::new", "album", "album_separated", "queued", False),
        ("Corvane", "artist", "test", "leased", True), ("Tessaly", "artist", "album_separated", "queued", False)]


def test_a_track_with_a_musicbrainz_id_row_of_its_own_moves_and_keeps_that_row(setup_url):
    """Such a row names its track and no album (0002's check); 0464 gave it one, which failed the whole move."""
    with isolatedPostgres._connect(setup_url) as connection:
        library_id, _other_library, token, moves = _families(connection)
        track_id, target = moves[0]
        connection.execute("""insert into library.local_mbid_assertions (library_id, track_id, target_kind, target_key,
              evidence_source, mbid_assertion_state) values (%s, %s, 'track', %s, 'test', 'unknown')""",
            (library_id, track_id, token))
        given = library_id, [track_id], [target]
        with pytest.raises(CheckViolation), connection.transaction():
            connection.execute(MOVE.format(name=_earlier_function(connection)), given).fetchall()

        moved = {row["key"] for row in connection.execute(MOVE.format(name="move_album_part_tracks"), given).fetchall()}

        assert moved == {target, f"{token}::split"}
        assert connection.execute("select track_id, album_id from library.local_mbid_assertions where target_key = %s",
                                  (token,)).fetchall() == [{"track_id": track_id, "album_id": None}]
        connection.rollback()


def _crowd(connection, others: int) -> tuple[int, int]:
    """`others` one-song albums, ten an artist: the stored tally of an artist (0369) counts that artist's albums,
    so one artist holding the whole library would measure the tally. The library and one album's id."""
    library_id, _none = _library(connection, pairs=0, others=others, other_artists=others // 10)
    return library_id, connection.execute(
        "select max(id) as id from library.local_albums where library_id = %s", (library_id,)).fetchone()["id"]


def _join_rows(setup_url, *, others: int, pairs: int) -> OperationCounts:
    counts = OperationCounts()
    with isolatedPostgres._connect(setup_url) as connection:
        library_id, bonus_ids = _library(connection, pairs=pairs, others=others,
                                         other_artists=others // 10)
        assert apply_bonus_joins(CountingConnection(connection, counts, scan_rows=True), library_id, bonus_ids)
        connection.rollback()
    return counts


def test_a_bonus_join_reads_no_more_in_a_large_library_of_many_artists(setup_url, capsys):
    small, large = _join_rows(setup_url, others=SMALL, pairs=1), _join_rows(setup_url, others=LARGE, pairs=1)
    many = _join_rows(setup_url, others=LARGE, pairs=20)
    with capsys.disabled():
        for label, counts in (("1, small", small), ("1, large", large), ("20, large", many)):
            print(f"\nbonus joins {label}: {counts.scanned_rows} rows; {largest_reads(counts)}")
    assert large.scanned_rows <= small.scanned_rows + 20, largest_reads(large)
    assert many.scanned_rows <= 20 * large.scanned_rows, largest_reads(many)


def _split_rows(setup_url, *, others: int, albums: int, analyzed: bool) -> OperationCounts:
    """Rows read to split `albums` albums of six songs in two, three songs each, by the function alone."""
    counts = OperationCounts()
    with isolatedPostgres._connect(setup_url) as connection:
        library_id, any_album = _crowd(connection, others)
        # Every other song has its file too, as in a library: of a table that fits in a page or two Postgres reads
        # every row for each key looked up.
        connection.execute("""insert into library.local_track_files (track_id, private_path, metadata)
            select id, 'C:/Music/' || track_key || '.flac', '{"scan_cache": {"stale": false}}'::jsonb
            from library.local_tracks where library_id = %s""", (library_id,))
        connection.execute("analyze library.local_track_files")
        root_id = connection.execute("""insert into library.library_roots (library_id,root_path,root_kind,is_active)
            values(%s,%s,'main_library',true) returning id""", (library_id, "/" + uuid4().hex)).fetchone()["id"]
        ids = _separating_albums(connection, library_id, root_id, any_album, albums)
        if analyzed:
            for table in ("local_albums", "local_tracks", "local_track_files"):
                connection.execute(f"analyze library.{table}")
        moves = connection.execute("""select tracks.id, albums.album_key || '::part::west' as key
            from library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id
            where albums.id = any(%s) and tracks.title like 'West%%'""", (ids,)).fetchall()
        assert len(moves) == 3 * albums
        moved = CountingConnection(connection, counts, scan_rows=True).execute(
            MOVE.format(name="move_album_part_tracks"),
            (library_id, [move["id"] for move in moves], [move["key"] for move in moves])).fetchall()
        assert len(moved) == 2 * albums
        connection.rollback()
    return counts


@pytest.mark.parametrize("analyzed", [True, False], ids=["fresh statistics", "statistics from before the albums"])
@pytest.mark.parametrize("albums", [1, 20])
def test_the_move_reads_the_albums_it_is_given_never_the_library(setup_url, albums, analyzed, capsys):
    large = _split_rows(setup_url, others=LARGE, albums=albums, analyzed=analyzed)
    with capsys.disabled():
        print(f"\nsplit {albums}, analyzed {analyzed}: {large.scanned_rows} rows; {largest_reads(large)}")
    assert large.unmeasured_reads == 0
    # Each album of six songs with its new part: some rows per track and album, triggers included.
    assert large.scanned_rows <= 200 * albums, largest_reads(large)


def _pass_rows(setup_url, *, others: int) -> OperationCounts:
    counts = OperationCounts()
    with isolatedPostgres._connect(setup_url) as connection:
        library_id, any_album = _crowd(connection, others)
        root_id = connection.execute("""insert into library.library_roots (library_id,root_path,root_kind,is_active)
            values(%s,%s,'main_library',true) returning id""", (library_id, "/" + uuid4().hex)).fetchone()["id"]
        ids = _separating_albums(connection, library_id, root_id, any_album, 1)
        for table in ("local_albums", "local_tracks", "local_track_files"):
            connection.execute(f"analyze library.{table}")
        assert len(refresh_album_separation_parts(
            CountingConnection(connection, counts, scan_rows=True), library_id, ids, OFF)) == 2
        connection.rollback()
    return counts


def test_the_separation_pass_splitting_one_album_reads_no_more_in_a_large_library(setup_url, capsys):
    small, large = _pass_rows(setup_url, others=SMALL), _pass_rows(setup_url, others=LARGE)
    with capsys.disabled():
        for label, counts in (("small", small), ("large", large)):
            print(f"\nthe pass, {label}: {counts.sql_statements} statements, {counts.scanned_rows} rows;"
                  f" {largest_reads(counts)}")
    assert large.sql_statements == small.sql_statements
    assert large.scanned_rows <= small.scanned_rows + 20, largest_reads(large)
