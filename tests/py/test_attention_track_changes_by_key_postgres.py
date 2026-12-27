"""library.capture_musicbrainz_attention_track_changes (0773) on real isolated PostgreSQL: it refreshes the artists
0369's did, in the same order, and reads the changed albums by id in a library of any size."""
from __future__ import annotations

import re

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import CountingConnection, OperationCounts, largest_reads
from tests.py.test_album_part_move_by_key_postgres import MIGRATIONS, _crowd, setup_url  # noqa: F401

LARGE = 4000
FUNCTION = r"create or replace function library\.capture_musicbrainz_attention_track_changes\(\).*?\nend \$\$;"


def _definition(migration: str) -> str:
    return re.search(FUNCTION, (MIGRATIONS / migration).read_text(encoding="utf-8"), re.DOTALL).group(0)


def _albums(connection):
    """Four albums: two of one artist, one of a second, one of none, with two songs each; name -> (id, track ids)."""
    library_id, _any = _crowd(connection, 20)
    artists = [connection.execute("""insert into library.local_artists (library_id,artist_key,name)
        values(%s,%s,%s) returning id""", (library_id, f"attention-{name}", name)).fetchone()["id"]
        for name in ("Corvane", "Tessaly")]
    albums = {}
    for name, artist_id in (("first", artists[0]), ("second", artists[0]), ("other", artists[1]), ("nameless", None)):
        album_id = connection.execute("""insert into library.local_albums (library_id,artist_id,album_key,title)
            values(%s,%s,%s,%s) returning id""", (library_id, artist_id, f"attention-{name}", name)).fetchone()["id"]
        albums[name] = album_id, [connection.execute("""insert into library.local_tracks
            (library_id,album_id,artist_id,track_key,title,disc_number,track_number)
            values(%s,%s,%s,%s,'Song',1,%s) returning id""",
            (library_id, album_id, artist_id, f"attention-{name}-{number}", number)).fetchone()["id"]
            for number in (1, 2)]
    return library_id, artists, albums


INSERT = """insert into library.local_tracks (library_id, album_id, track_key, title, disc_number, track_number)
    select %(library_id)s, album_id, 'attention-new-' || n, 'New', 1, 9
    from unnest(%(targets)s::bigint[]) with ordinality as given(album_id, n)"""
DELETE = "delete from library.local_tracks where id = any(%(tracks)s)"
MOVE = """update library.local_tracks tracks set album_id = given.album_id
    from unnest(%(tracks)s::bigint[], %(targets)s::bigint[]) as given(track_id, album_id)
    where tracks.id = given.track_id"""
RETITLE = "update library.local_tracks set title = 'Retitled' where id = any(%(tracks)s)"


@pytest.mark.parametrize("statement, tracks, targets, refreshed", [
    (INSERT, [], ["other"], ["Tessaly"]),
    (INSERT, [], ["nameless"], []),
    (INSERT, [], ["other", "second", "first", "first", "nameless"], ["Corvane", "Tessaly"]),
    (DELETE, ["first"], [], ["Corvane"]),
    (DELETE, ["nameless"], [], []),
    (DELETE, ["other", "other", "first", "second", "nameless"], [], ["Corvane", "Tessaly"]),
    (MOVE, ["first"], ["second"], ["Corvane"]),
    (MOVE, ["other"], ["nameless"], ["Tessaly"]),
    (MOVE, ["other", "first", "nameless", "second"], ["first", "other", "second", "second"], ["Corvane", "Tessaly"]),
    (RETITLE, ["first", "other"], [], []),
], ids=["insert one", "insert one, no artist", "insert many", "delete one", "delete one, no artist", "delete many",
        "move one", "move one to an album of no artist", "move many", "a title only"])
def test_the_same_artists_are_refreshed_in_the_same_order(setup_url, statement, tracks, targets, refreshed):  # noqa: F811
    with isolatedPostgres._connect(setup_url) as connection:
        library_id, artists, albums = _albums(connection)
        # Each name in `tracks` takes the next song of that album.
        songs = {name: iter(ids) for name, (_album_id, ids) in albums.items()}
        params = {"library_id": library_id, "tracks": [next(songs[name]) for name in tracks],
                  "targets": [albums[name][0] for name in targets]}
        seen = {}
        for migration in ("0369_count_musicbrainz_artist_present_albums.sql",
                          "0773_read_attention_albums_of_changed_tracks_by_key.sql"):
            with connection.transaction(force_rollback=True):
                connection.execute(_definition(migration))
                connection.execute(statement, params)
                stored = [tuple(row.values()) for row in connection.execute("""select artists.name,
                      attention.album_count, attention.present_album_count, attention.pending
                    from library.local_artists artists left join library.musicbrainz_artist_attention attention
                      on attention.local_artist_id = artists.id where artists.id = any(%s) order by artists.id""",
                    (artists,)).fetchall()]
            with connection.transaction(force_rollback=True):
                # The calls themselves, recorded in the place of the refresh.
                connection.execute(_definition(migration))
                connection.execute("""create table library.refresh_calls (
                    call bigint generated always as identity, library_id bigint, artist_id bigint)""")
                connection.execute("""create or replace function library.refresh_musicbrainz_artist_attention(
                      p_library_id bigint, p_artist_id bigint) returns void language sql as
                    'insert into library.refresh_calls (library_id, artist_id) values (p_library_id, p_artist_id)'""")
                connection.execute(statement, params)
                calls = [(row["library_id"], row["artist_id"]) for row in connection.execute(
                    "select library_id, artist_id from library.refresh_calls order by call").fetchall()]
            seen[migration] = stored, calls
        connection.rollback()
    earlier, now = seen.values()
    assert now == earlier
    names = dict(zip(artists, ("Corvane", "Tessaly")))
    assert [names[artist_id] for _library_id, artist_id in now[1]] == refreshed


@pytest.mark.parametrize("statement", [INSERT, DELETE, MOVE], ids=["insert", "delete", "move"])
def test_a_change_of_many_tracks_reads_their_albums_never_the_library(setup_url, statement, capsys):  # noqa: F811
    counts = OperationCounts()
    with isolatedPostgres._connect(setup_url) as connection:
        library_id, _any = _crowd(connection, LARGE)
        chosen = connection.execute("""select tracks.id, tracks.album_id from library.local_tracks tracks
            where tracks.library_id = %s order by tracks.id limit 40""", (library_id,)).fetchall()
        # Twenty songs change album, go or come; the other twenty albums are where the moved ones go.
        params = {"library_id": library_id, "tracks": [row["id"] for row in chosen[:20]],
                  "targets": [row["album_id"] for row in chosen[20:]]}
        CountingConnection(connection, counts, scan_rows=True).execute(statement, params)
        connection.rollback()
    albums = counts.scanned_by_table["library.local_albums"]
    with capsys.disabled():
        print(f"\n20 tracks: {counts.scanned_rows} rows, {albums} of them albums; {largest_reads(counts)}")
    # Up to forty albums of as many artists of ten albums each: the tallies, not the library.
    assert albums < LARGE / 4, largest_reads(counts)
