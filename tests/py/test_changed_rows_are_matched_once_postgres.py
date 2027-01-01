"""0607, 0659 and 0796 on real isolated PostgreSQL: what a trigger reads to match each changed row's old form with its new
one grows with the rows, also in a session that changed a single row first. A session keeps the plan of its first call, and
a plain or left join planned for one row compares each row with each. Synthetic rows only.

A plan inside a trigger function cannot be read without a superuser. So each statement is taken from the function as the
database holds it, prepared over tables of the same columns that hold one row, and run again once they hold many: the
same planner, the same kept plan, and the rows it read counted by EXPLAIN ANALYZE."""
from __future__ import annotations

import json
import re

from psycopg.rows import tuple_row
import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_album_separation_trigger_queries_postgres import AFTER, BEFORE
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

MANY = 300
# A few reads of each row, never each row with each: that is 90,000.
MOST_READ = 6 * MANY
DISCOGS = ({"discogs_release_id": 1}, {"discogs_release_id": 2})
STATE = ({"state": "found"}, {"state": "not_found"})
RELEASE = ({"state": "release"}, {"state": "release_group"})
# The statements that match changed rows, in the function's order: (table, a watched value before and after), and whether
# a row whose key changed names its new key.
FUNCTIONS = {
    "capture_album_separation_changes": [
        ("library.local_tracks", ({"title": "One"}, {"title": "Two"}), None),
        ("library.local_track_files", ({"private_path": "/one"}, {"private_path": "/two"}), None),
        ("ops.metadata_enrichment_jobs", ({"job_kind": "musicbrainz_album_releases", "state": "leased"},
                                          {"job_kind": "musicbrainz_album_releases", "state": "succeeded"}), None),
        ("library.local_artist_musicbrainz_matches", ({"state": "pending"}, {"state": "not_found"}), None),
        ("library.local_albums", ({"cover_path": "/one.jpg"}, {"cover_path": "/two.jpg"}), None),
        ("library.local_album_additional_artworks", ({"cover_path": "/one.jpg"}, {"cover_path": "/two.jpg"}), None),
        ("library.local_album_musicbrainz_releases", RELEASE, False),
        ("library.local_album_discogs_lookups", STATE, False),
        ("library.local_album_artist_identities", ({"decision_source": "automatic"}, {"decision_source": "manual"}), False),
        ("app.album_ratings", ({"rating": 7}, {"rating": 8}), None),
    ],
    "refresh_album_types_by_key": [
        ("library.local_album_musicbrainz_releases",
         ({"diagnostic": "budget_exhausted"}, {"diagnostic": None}), True),
        ("library.local_album_discogs_lookups", STATE, True),
        ("library.local_album_discogs_releases", DISCOGS, True),
    ],
    "refresh_contributions_by_album": [
        ("library.local_album_musicbrainz_releases", RELEASE, True),
        ("library.local_album_discogs_lookups", STATE, True),
        ("library.local_album_discogs_editions", ({"state": "matched"}, {"state": "partial"}), True),
        ("library.local_album_discogs_releases", DISCOGS, True),
    ],
}
CASES = [pytest.param(name, place, id=f"{name}-{place}-{table.split('.')[1]}")
         for name, listed in FUNCTIONS.items() for place, (table, _values, _renamed) in enumerate(listed)]


@pytest.fixture
def connection(watcher_repair_inventory):  # noqa: F811
    with isolatedPostgres._connect(watcher_repair_inventory.setup_url) as opened:
        opened.execute("set local plan_cache_mode = force_generic_plan")
        yield opened
        opened.rollback()


def _matching_statements(source):
    """Each statement that matches the old rows with the new ones, ready to prepare: without its INTO."""
    found = []
    for part in re.sub(r"--[^\n]*", "", source).split(";"):
        query = re.search(r"(?:\bthen\b|\belse\b|\A)\s*(select\b.*)", part, re.S)
        if query is not None and all(re.search(rf"\b{rows}\b", query[1]) for rows in ("old_rows", "new_rows")):
            found.append(re.sub(r"\binto\s+\w+(\s*,\s*\w+)*(?=\s+from\b)", "", query[1], count=1))
    return found


def _source(connection, name):
    return connection.execute("select prosrc from pg_proc where oid = %s::regprocedure", (f"library.{name}()",)).fetchone()["prosrc"]


def _fill(connection, table, values, numbers, *, new_key="key-"):
    """One old and one new row for each number, alike but for ``values`` and the new row's key."""
    for name, value, key in (("old_rows", values[0], "key-"), ("new_rows", values[1], new_key)):
        connection.execute(f"""insert into {name} select (jsonb_populate_record(null::{table}, %s::jsonb || jsonb_build_object(
              'id', n, 'library_id', 1, 'album_id', n, 'track_id', n, 'artist_id', n, 'local_artist_id', n, 'account_id', 1,
              'slot', 1, 'position', 0, 'album_key', %s::text || n))).* from unnest(%s::int[]) n""",
                           (json.dumps(value), key, list(numbers)))


def _prepared_for_one_row(connection, statement, table, values):
    for name in ("old_rows", "new_rows"):
        connection.execute(f"create temporary table {name} on commit drop as select * from {table} where false")
    _fill(connection, table, values, [1])
    connection.execute("analyze old_rows")
    connection.execute("analyze new_rows")
    connection.execute(f"prepare matched as {statement}")
    connection.execute("execute matched")


def _nodes(plan):
    yield plan
    for inner in plan.get("Plans", ()):
        yield from _nodes(inner)


def _most_read(connection):
    """The most rows a single step of the kept plan went through, with every changed row there."""
    [plan] = connection.execute("explain (analyze, timing off, format json) execute matched").fetchone()["QUERY PLAN"]
    return max((node.get("Actual Rows", 0) + node.get("Rows Removed by Join Filter", 0)) * node.get("Actual Loops", 1)
               for node in _nodes(plan["Plan"]))


def test_every_match_by_id_in_0796_is_written_as_later_migrations_look_for_it():
    """Migrations that change this function where it stands find its joins by their text, and stop at any other."""
    by_id = [line.strip() for line in AFTER.splitlines() if re.search(r"\bo\.id\b|\bn\.id\b", line)]
    assert by_id == ["from new_rows n full join old_rows o on o.id = n.id"] * 6


def test_every_statement_that_matches_changed_rows_is_listed(connection):
    assert {name: len(_matching_statements(_source(connection, name))) for name in FUNCTIONS} == {
        name: len(listed) for name, listed in FUNCTIONS.items()}


@pytest.mark.parametrize(("name", "place"), CASES)
def test_many_changed_rows_are_matched_once_after_a_change_of_one_row(connection, name, place):
    table, values, _renamed = FUNCTIONS[name][place]
    _prepared_for_one_row(connection, _matching_statements(_source(connection, name))[place], table, values)
    _fill(connection, table, values, range(2, MANY + 1))

    assert MANY <= _most_read(connection) <= MOST_READ


def test_the_count_tells_a_comparison_of_each_row_with_each(connection):
    """The first of these joins as it was before."""
    table, values, _renamed = FUNCTIONS["capture_album_separation_changes"][0]
    _prepared_for_one_row(connection, _matching_statements(BEFORE)[0], table, values)
    _fill(connection, table, values, range(2, MANY + 1))

    assert _most_read(connection) >= MANY * (MANY - 1)


@pytest.mark.parametrize(("name", "place"), [case for case in CASES if FUNCTIONS[case.values[0]][case.values[1]][2] is not None])
def test_an_answer_under_a_new_key_is_named_by_that_key_alone(connection, name, place):
    """No family is looked at again for an answer that only took its album's new key. A type and a contribution are worked
    out for the album of the new key. The old form may come along without a key, which names no album."""
    table, values, counts = FUNCTIONS[name][place]
    _prepared_for_one_row(connection, _matching_statements(_source(connection, name))[place], table, values)
    connection.execute("truncate old_rows, new_rows")
    _fill(connection, table, values, [1, 2], new_key="renamed-")

    libraries, keys, *_decisions = connection.cursor(row_factory=tuple_row).execute("execute matched").fetchone()
    named = sorted((library, key) for library, key in zip(libraries or [], keys or [], strict=True) if key is not None)
    assert named == ([(1, "renamed-1"), (1, "renamed-2")] if counts else [])


def test_the_album_an_answer_goes_to_gets_its_type_and_its_contribution(connection):
    """Two answers go from one album to another in one statement: one with a type, one whose release group has none."""
    albums = """from library.local_albums albums where albums.album_key in ('to-typed', 'to-open')"""
    connection.execute("""with artist as (
          insert into library.local_artists (library_id, artist_key, name)
          select id, 'changed-key', 'Changed Key' from library.libraries where library_kind = 'local' returning id, library_id)
        insert into library.local_albums (library_id, artist_id, album_key, title)
        select library_id, id, keys, keys from artist, unnest(array['from-typed', 'from-open', 'to-typed', 'to-open']) keys""")
    connection.execute("""insert into integration.musicbrainz_release_groups (mbid, title, primary_type, refreshed_at)
        values (md5('typed')::uuid, 'Typed', 'Album', now()), (md5('open')::uuid, 'Open', null, now())""")
    connection.execute("""insert into library.local_album_musicbrainz_releases
          (library_id, album_key, state, release_group_mbid, signals, matcher_version, observed_at)
        select library_id, album_key, 'release_group', md5(split_part(album_key, '-', 2))::uuid, '{}', 1, now()
        from library.local_albums where album_key in ('from-typed', 'from-open')""")
    shown = f"""select albums.album_key,
          (select types.album_type from library.local_album_types types where types.album_id = albums.id) as album_type,
          exists (select 1 from library.musicbrainz_contribution_items items where items.album_id = albums.id
                  and items.kind = 'release_type' and items.is_open) as listed {albums}"""

    def ends_with():
        return {key: rest for key, *rest in connection.cursor(row_factory=tuple_row).execute(shown).fetchall()}

    assert ends_with() == {"to-typed": [None, False], "to-open": [None, False]}
    connection.execute("""update library.local_album_musicbrainz_releases
        set album_key = replace(album_key, 'from-', 'to-') where album_key in ('from-typed', 'from-open')""")
    assert ends_with() == {"to-typed": ["studio", False], "to-open": ["unknown", True]}
