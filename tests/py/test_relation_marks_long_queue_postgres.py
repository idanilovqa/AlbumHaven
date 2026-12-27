"""library.mark_relation_albums_dirty (0941) on real isolated PostgreSQL: it leaves the marks 0495's function left,
and finds each changed album's own rows by key however many albums wait in the relation queue, are in the Series tree
or have a release decision, with statistics from before those rows or fresh ones."""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations/postgres"
NAME = "mark_relation_albums_dirty"
QUEUE, SERIES, DECISIONS = ("local_relation_dirty_albums", "series_tree_albums", "local_album_musicbrainz_releases")
LONG = 4000
_FIRST = 9_300_000


@pytest.fixture
def connection():
    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    with isolatedPostgres._connect(setup_url) as opened:
        yield opened
        opened.rollback()


def _definition(migration: str) -> str:
    text = (MIGRATIONS / migration).read_text(encoding="utf-8")
    return re.search(rf"create or replace function library\.{NAME}\(.*?\nend \$\$;", text, re.DOTALL).group(0)


EARLIER = _definition("0495_mark_series_only_for_albums_that_can_have_one.sql")


def _albums(connection, count: int) -> int:
    """`count` albums by fixed ids, without marks; the gallery has published generation 7. The library's id."""
    library = connection.execute("""select libraries.id from app.bootstrap_owners owners
        join library.libraries libraries on libraries.owner_account_id = owners.account_id
        where owners.owner_key = 'local-bootstrap-owner' and libraries.name = 'Local Library'
          and libraries.library_kind = 'local'""").fetchone()["id"]
    values = {"library": library, "first": _FIRST, "count": count}
    connection.execute("""insert into library.local_artists (id, library_id, artist_key, name) overriding system value
        values (%(first)s, %(library)s, 'queue-artist', 'Corvane')""", values)
    connection.execute("""insert into library.local_albums (id, library_id, artist_id, album_key, title)
        overriding system value select %(first)s + n, %(library)s, %(first)s, 'queue::' || n, 'Album ' || n
        from generate_series(1, %(count)s) n""", values)
    for table in (QUEUE, "problematic_index_dirty_albums", "series_tree_dirty_albums"):
        connection.execute(f"delete from library.{table}")
    connection.execute("""insert into library.gallery_projection_state (library_id, generation) values (%(library)s, 7)
        on conflict (library_id) do update set generation = 7, last_invalidation_xid = null""", values)
    return library


def _decide(connection, library: int, where: str) -> None:
    """A stored decision for the albums `n` names, without what a new decision itself marks."""
    connection.execute(f"alter table library.{DECISIONS} disable trigger user")
    connection.execute(f"""insert into library.{DECISIONS} (library_id, album_key, state, diagnostic, matcher_version,
          observed_at) select library_id, album_key, 'unresolved', 'no_title_match', 14, now()
        from library.local_albums cross join lateral (select id - {_FIRST}) numbered(n)
        where library_id = %s and id > {_FIRST} and {where}""", (library,))
    connection.execute(f"alter table library.{DECISIONS} enable trigger user")


def _rows_read(connection) -> dict[str, int]:
    return {row["relname"]: row["read"] for row in connection.execute(
        "select relname, seq_tup_read + coalesce(idx_tup_fetch, 0) as read from pg_stat_xact_user_tables"
        " where schemaname = 'library' and relname = any(%s)", ([QUEUE, SERIES, DECISIONS],)).fetchall()}


def _read_by_change(connection, *, changed: int, fresh: bool) -> dict[str, int]:
    """Rows of the three tables read to mark `changed` albums while `LONG` albums wait in the queue, and as many are
    in the Series tree and decided; the changed ones are among them."""
    library = _albums(connection, LONG)
    tables = f"library.{QUEUE}, library.{SERIES}, library.{DECISIONS}"
    connection.execute(f"analyze {tables}")
    connection.execute(f"""insert into library.{QUEUE} (library_id, album_id, album_keys, first_inventory_revision,
          first_gallery_generation) select library_id, id, array[album_key], 0, 7 from library.local_albums
        where library_id = %s and id > {_FIRST}""", (library,))
    connection.execute(f"alter table library.{SERIES} disable trigger user")
    connection.execute(f"""insert into library.{SERIES} (library_id, album_id, series_mbid, categories)
        select library_id, id, '00000000-0000-4000-8000-000000000001', array['studio'] from library.local_albums
        where library_id = %s and id between {_FIRST} + 1 and {_FIRST} + {LONG} - 5""", (library,))
    connection.execute(f"alter table library.{SERIES} enable trigger user")
    _decide(connection, library, "true")
    if fresh:
        connection.execute(f"analyze {tables}")
    before = _rows_read(connection)
    connection.execute("select library.mark_relation_albums_dirty(array_agg(library_id), array_agg(id),"
                       " array_agg(album_key)) from library.local_albums where library_id = %s and id > %s",
                       (library, _FIRST + LONG - changed))
    after = _rows_read(connection)
    marked = connection.execute("select count(*) as marked from library.series_tree_dirty_albums").fetchone()["marked"]
    assert marked == changed
    return {table: after.get(table, 0) - before.get(table, 0) for table in (QUEUE, SERIES, DECISIONS)}


@pytest.mark.parametrize("fresh", [False, True], ids=["statistics from before the queue", "fresh statistics"])
@pytest.mark.parametrize("changed", [9, 40, 400])
def test_live_changed_albums_find_their_own_rows_in_a_long_queue(connection, changed, fresh):
    read = _read_by_change(connection, changed=changed, fresh=fresh)
    print(f"\n{changed} changed, fresh {fresh}: {read}")
    # Its queue row, its Series row (all but the last five have one) and, for those five, its decision.
    assert read[QUEUE] <= changed and read[SERIES] <= changed and read[DECISIONS] <= 5, read


def _marks(connection, library: int, *, albums: range) -> dict[str, list[tuple]]:
    """The three mark tables after the function ran for `albums`, some of which were queued before, each its own way."""
    connection.execute(f"""insert into library.{QUEUE} (library_id, album_id, album_keys, first_inventory_revision,
          first_gallery_generation, first_change_xid)
        select %s, {_FIRST} + n, held.album_keys, 3, held.generation, '5'::xid8
        from generate_series(1, 60) n
        cross join lateral (select case n %% 6
            when 1 then array['queue::' || n]                      -- queued with its key: left alone
            when 2 then array['queue::' || n, 'queue::older']      -- with one key more: left alone
            when 3 then array['queue::older']                      -- under another key: gains its key
            else array['queue::' || n] end as album_keys,
          case when n %% 6 = 4 then null when n %% 6 = 5 then 9 else 4 end::bigint as generation) held
        where n %% 6 > 0 on conflict do nothing""", (library,))  # n % 6 = 4: not published; = 0: not queued
    ids = [_FIRST + n for n in albums] * 2 + [None, _FIRST + 5000]
    keys = [None] * len(albums) + [f"queue::was {n}" if n % 5 == 0 else f"queue::{n}" for n in albums] + [None, "gone"]
    connection.execute(f"select library.{NAME}(%s::bigint[], %s::bigint[], %s::text[])", ([library] * len(ids), ids, keys))
    own = "marked_xid = pg_current_xact_id() as own"
    return {table: [tuple(row.values()) for row in connection.execute(query).fetchall()] for table, query in {
        QUEUE: f"""select library_id, album_id, array(select unnest(album_keys) order by 1) as keys,
              first_inventory_revision, first_gallery_generation,
              case when first_change_xid = pg_current_xact_id() then 'own' else first_change_xid::text end as xid
            from library.{QUEUE} order by 1, 2""",
        "problematic": f"select library_id, album_id, {own} from library.problematic_index_dirty_albums order by 1, 2",
        "series": f"select library_id, album_id, {own} from library.series_tree_dirty_albums order by 1, 2",
    }.items()}


@pytest.mark.parametrize("albums", [range(1, 4), range(1, 61)], ids=["small change", "large change"])
def test_live_the_marks_are_the_earlier_functions_marks(connection, albums):
    library = _albums(connection, 60)
    connection.execute(f"alter table library.{SERIES} disable trigger user")
    connection.execute(f"""insert into library.{SERIES} (library_id, album_id, series_mbid, categories)
        select %s, {_FIRST} + n, ('00000000-0000-4000-8000-00000000000' || place)::uuid, array['studio']
        from generate_series(2, 60, 7) n, generate_series(1, 2) place""", (library,))
    connection.execute(f"alter table library.{SERIES} enable trigger user")
    _decide(connection, library, "n %% 7 = 3")
    # A decision under the key an album had before, which another album has now; that album's own marks go.
    connection.execute(f"""insert into library.local_albums (id, library_id, artist_id, album_key, title)
        overriding system value values ({_FIRST} + 70, %s, {_FIRST}, 'queue::was 5', 'Album 70')""", (library,))
    for table in (QUEUE, "problematic_index_dirty_albums", "series_tree_dirty_albums"):
        connection.execute(f"delete from library.{table}")
    connection.execute("update library.gallery_projection_state set generation = 7, last_invalidation_xid = null"
                       " where library_id = %s", (library,))
    connection.execute(f"alter table library.{DECISIONS} disable trigger user")
    connection.execute(f"""insert into library.{DECISIONS} (library_id, album_key, state, diagnostic, matcher_version,
        observed_at) values (%s, 'queue::was 5', 'unresolved', 'no_title_match', 14, now())""", (library,))
    connection.execute(f"alter table library.{DECISIONS} enable trigger user")

    with connection.transaction(force_rollback=True):
        now = _marks(connection, library, albums=albums)
    with connection.transaction(force_rollback=True):
        connection.execute(EARLIER)
        earlier = _marks(connection, library, albums=albums)

    assert now == earlier
    # And what that is, so the two cannot agree on nothing.
    series = {row[1] - _FIRST for row in now["series"]}
    expected = {n for n in albums if n % 7 in (2, 3)} | ({5} if 5 in albums else set())
    assert series == expected
    queue = {row[1] - _FIRST: row[2:5] for row in now[QUEUE] if row[1]}
    assert queue[1] == (["queue::1"], 3, 4) and queue[2] == (["queue::2", "queue::older"], 3, 4)
    assert queue[3] == (["queue::3", "queue::older"], 3, 4)
    if len(albums) > 3:
        assert queue[4][2] == 7, "a row not published yet takes the generation"
        assert queue[5] == (["queue::5", "queue::was 5"], 3, 9)
        assert queue[6][0] == ["queue::6"] and queue[6][2] == 7
    assert [row for row in now[QUEUE] if row[1] == 0], "a song without an album journals album zero"
    assert all(row[1] > 0 for row in now["problematic"] + now["series"])


def test_live_the_function_keeps_its_owner_and_grants(connection):
    facts = """select pg_get_userbyid(proowner) as owner, proacl::text as grants, prosecdef, provolatile, proconfig
        from pg_proc where oid = 'library.mark_relation_albums_dirty(bigint[], bigint[], text[])'::regprocedure"""
    now = connection.execute(facts).fetchone()
    connection.execute(EARLIER)
    earlier = connection.execute(facts).fetchone()
    assert now == earlier
    assert not connection.execute("""select has_function_privilege('public',
        'library.mark_relation_albums_dirty(bigint[], bigint[], text[])', 'execute') as open""").fetchone()["open"]
