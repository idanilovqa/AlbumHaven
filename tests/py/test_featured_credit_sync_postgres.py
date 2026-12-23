"""A save's credit sync does each step once per credit, however little the planner knows of the tables.

A library's first full scan writes its albums and credits and synchronizes the credits in one transaction, so no
table has statistics. The sync then parsed the snapshot's credits again for every stored one. A save of some albums
synchronizes only theirs, and did the same.
"""
from __future__ import annotations

import json

import pytest

from music_app.services import scan_cache_persistence
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip

SMALL, LARGE = 50, 1_000
ALBUMS_PER_ARTIST = 10

FULL = scan_cache_persistence._synchronize_local_album_featured_artists_sql()
TARGETED = scan_cache_persistence._synchronize_targeted_local_album_featured_artists_sql()
# The full sync as it was: what the current one must delete, credit for credit.
_FORMER_FULL = """
    with bootstrap_context as (
      select library.libraries.id as library_id
      from app.bootstrap_owners
      join library.libraries
        on library.libraries.owner_account_id = app.bootstrap_owners.account_id
       and library.libraries.name = 'Local Library'
       and library.libraries.library_kind = 'local'
      where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
      limit 1
    ),
    current_featured_rows as (
      select
        library.local_albums.id as album_id,
        library.local_artists.id as artist_id,
        incoming.featured_kind
      from jsonb_to_recordset(%(current_featured_rows)s::jsonb)
        as incoming(album_key text, artist_key text, featured_kind text)
      join bootstrap_context on true
      join library.local_albums
        on library.local_albums.library_id = bootstrap_context.library_id
       and library.local_albums.album_key = incoming.album_key
      join library.local_artists
        on library.local_artists.library_id = bootstrap_context.library_id
       and library.local_artists.artist_key = incoming.artist_key
    )
    delete from library.local_album_featured_artists
    using bootstrap_context
    where library.local_album_featured_artists.library_id = bootstrap_context.library_id
      and library.local_album_featured_artists.metadata ->> 'source'
          = any(%(synchronized_sources)s::text[])
      and not exists (
        select 1
        from current_featured_rows
        where current_featured_rows.album_id = library.local_album_featured_artists.album_id
          and current_featured_rows.artist_id = library.local_album_featured_artists.artist_id
          and current_featured_rows.featured_kind = library.local_album_featured_artists.featured_kind
      )
"""
# The targeted sync as it was: the same, over the affected albums only.
_FORMER_TARGETED = _FORMER_FULL.replace(
    "    current_featured_rows as (", """    affected_albums as (
      select library.local_albums.id as album_id
      from unnest(%(affected_album_keys)s::text[]) as affected(album_key)
      join bootstrap_context on true
      join library.local_albums
        on library.local_albums.library_id = bootstrap_context.library_id
       and library.local_albums.album_key = affected.album_key
    ),
    current_featured_rows as (""").replace(
    "using bootstrap_context\n", "using bootstrap_context, affected_albums\n").replace(
    "      and not exists (", """      and library.local_album_featured_artists.album_id = affected_albums.album_id
      and not exists (""")


@pytest.fixture
def connection(monkeypatch):
    """One transaction that is never committed: what it writes has no statistics, as in a first full scan."""
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    with isolatedPostgres._connect(runtime_url) as connection:
        yield connection
        connection.rollback()


def _credit(album: int, artist: int | None = None, kind: str | None = "owner") -> dict[str, object]:
    return {"album_key": f"album {album}", "artist_key": f"artist {album // ALBUMS_PER_ARTIST if artist is None else artist}",
            "featured_kind": kind}


def _write_library(connection, albums: int) -> None:
    """``albums`` albums, ten an artist, each with its owner's credit."""
    library_id = connection.execute(
        "select id from library.libraries where name = 'Local Library' and library_kind = 'local'").fetchone()["id"]
    parameters = {"library_id": library_id, "last": albums - 1, "per_artist": ALBUMS_PER_ARTIST}
    connection.execute(
        """insert into library.local_artists (library_id, artist_key, name, sort_name)
           select %(library_id)s, 'artist ' || n, 'Artist ' || n, 'Artist ' || n
           from generate_series(0, %(last)s / %(per_artist)s) as n""", parameters)
    connection.execute(
        """insert into library.local_albums (library_id, artist_id, album_key, title)
           select %(library_id)s, artists.id, 'album ' || n, 'Album ' || n
           from generate_series(0, %(last)s) as n
           join library.local_artists as artists
             on artists.library_id = %(library_id)s and artists.artist_key = 'artist ' || n / %(per_artist)s""", parameters)
    connection.execute(
        """insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind, metadata)
           select library_id, id, artist_id, 'owner', '{"source": "runtime_scan_cache"}'
           from library.local_albums where library_id = %(library_id)s""", parameters)
    assert _statistics(connection) == {-1.0}, "a table was analyzed: this no longer shows a first scan"


def _statistics(connection) -> set[float]:
    return {float(row["reltuples"]) for row in connection.execute(
        """select reltuples from pg_class where oid in ('library.local_artists'::regclass,
             'library.local_albums'::regclass, 'library.local_album_featured_artists'::regclass)""").fetchall()}


def _parameters(credits: list[dict[str, object]], affected: range) -> dict[str, object]:
    return {"current_featured_rows": json.dumps(credits), "affected_album_keys": [f"album {album}" for album in affected],
            "synchronized_sources": scan_cache_persistence._SYNCHRONIZED_FEATURED_ARTIST_SOURCES}


def _nodes(node: dict) -> list[dict]:
    return [node, *(found for child in node.get("Plans", ()) for found in _nodes(child))]


def _sync_work(connection, sql: str, credits: int) -> dict[str, int]:
    """How often the sync parses the snapshot's credits, and the row pairs its joins compared and threw away."""
    _write_library(connection, credits)
    plan = connection.execute(
        "explain (analyze, timing off, format json) " + sql,
        _parameters([_credit(album) for album in range(credits)], range(credits))).fetchone()["QUERY PLAN"][0]["Plan"]
    connection.rollback()
    nodes = _nodes(plan)
    parses = [node["Actual Loops"] for node in nodes if node.get("Function Name") == "jsonb_to_recordset"]
    assert len(parses) == 1, plan
    return {"parses": parses[0],
            "discarded_pairs": sum(round(node.get("Rows Removed by Join Filter", 0) * node["Actual Loops"]) for node in nodes)}


@pytest.mark.parametrize("sql", [FULL, TARGETED], ids=["full", "targeted"])
def test_live_the_credit_sync_reads_the_snapshots_credits_once_without_planner_statistics(connection, sql):
    assert _sync_work(connection, sql, SMALL) == {"parses": 1, "discarded_pairs": 0}
    assert _sync_work(connection, sql, LARGE) == {"parses": 1, "discarded_pairs": 0}


@pytest.mark.parametrize("sql", [_FORMER_FULL, _FORMER_TARGETED], ids=["full", "targeted"])
def test_live_the_former_credit_sync_fails_that_contract(connection, sql):
    """The seeded defect: the syncs these replaced parsed the credits once for every stored credit."""
    assert _sync_work(connection, sql, SMALL)["parses"] == SMALL


@pytest.mark.parametrize("sql, former, affected, stale", [
    (FULL, _FORMER_FULL, range(40), 13), (TARGETED, _FORMER_TARGETED, range(35), 8),
    (TARGETED, _FORMER_TARGETED, range(2, 3), 1),
], ids=["full", "targeted", "targeted-one-album"])
def test_live_the_credit_sync_deletes_exactly_what_the_former_one_did(connection, sql, former, affected, stale):
    _write_library(connection, 40)
    # Beside each album's owner: a guest, a member, a credit of the earlier backfill and one made by hand.
    for album, artist, kind, source in (
        (1, 3, "featured_track_artist", "runtime_scan_cache"), (2, 3, "featured_track_artist", "runtime_scan_cache"),
        (3, 2, "featured_member", "runtime_scan_cache"), (4, 2, "featured_member", "repair_featured_artist_backfill"),
        (5, 2, "featured_member", "manual"),
    ):
        connection.execute(
            """insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind, metadata)
               select albums.library_id, albums.id, artists.id, %s, jsonb_build_object('source', %s::text)
               from library.local_albums albums join library.local_artists artists on artists.library_id = albums.library_id
               where albums.album_key = %s and artists.artist_key = %s""",
            (kind, source, f"album {album}", f"artist {artist}"))
    snapshot = [
        *(_credit(album) for album in range(30)),  # the last ten albums' owners are gone
        _credit(1, 3, "featured_track_artist"),  # kept
        _credit(3, 2, "owner"),  # the member became an owner: another kind is another credit
        _credit(7, None, None), _credit(999), _credit(8, 999),  # no kind, no such album, no such artist
    ]

    def remaining(sql: str) -> list[tuple]:
        connection.execute("savepoint before_sync")
        connection.execute(sql, _parameters(snapshot, affected))
        rows = connection.execute(
            """select albums.album_key, artists.artist_key, credits.featured_kind, credits.metadata ->> 'source' as source
               from library.local_album_featured_artists credits
               join library.local_albums albums on albums.id = credits.album_id
               join library.local_artists artists on artists.id = credits.artist_id""").fetchall()
        connection.execute("rollback to savepoint before_sync")
        return sorted(tuple(row.values()) for row in rows)

    now = remaining(sql)

    assert now == remaining(former)
    assert len(now) == 45 - stale
    assert ("album 1", "artist 3", "featured_track_artist", "runtime_scan_cache") in now
    assert ("album 5", "artist 2", "featured_member", "manual") in now, "a credit the scan does not own stays"
