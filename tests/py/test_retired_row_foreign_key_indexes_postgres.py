"""Deleting an artist, album or track row checks every table that references it, once per deleted row.

A referencing table with no index led by its foreign-key columns is read whole for each of those checks, so a
save that retires one artist reads one row per artist of the library. PostgreSQL 18 can skip-scan a wider
index and hides it; PostgreSQL 17 cannot."""

from __future__ import annotations

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401

RETIRED_TABLES = ("library.local_artists", "library.local_albums", "library.local_tracks",
                  "library.local_track_files")
# The MusicBrainz artist rows the artist tables reference: nothing deletes one today.
MIRROR_TABLES = ("integration.musicbrainz_artists",)

# References known to lack such an index that this change does not own, each with its reason. Nothing else may.
EXPLAINED: dict[str, str] = {}

# Every foreign key whose columns no valid index leads (in any order), to a retired table, to a table whose
# rows are deleted with a retired row (cascade, any depth), or to a mirror table. The index holds every row, or
# every row where one of the referencing columns is set: a reference check compares each of them with a value, never
# with a null, so the planner may use such an index for it.
_UNINDEXED_SQL = """
    with recursive deleted(relation, root) as (
      select parent::regclass::oid, parent from unnest(%(parents)s::text[]) as parent
      union
      select cascade.conrelid, deleted.root
      from deleted join pg_constraint as cascade
        on cascade.contype = 'f' and cascade.confrelid = deleted.relation and cascade.confdeltype = 'c'
       -- A retired table reached from another one is followed from its own start only.
       and cascade.conrelid <> all(%(parents)s::regclass[]::oid[])
    ), checked as (
      select relation, array_agg(root order by root) as roots from deleted group by relation
      union all
      select mirror::regclass::oid, array[mirror] from unnest(%(mirrors)s::text[]) as mirror
    )
    select child.relnamespace::regnamespace::text || '.' || child.relname as child,
           (select string_agg(attname, ', ' order by ordinality)
            from unnest(reference.conkey) with ordinality as key(attnum, ordinality)
            join pg_attribute on attrelid = reference.conrelid and pg_attribute.attnum = key.attnum) as columns,
           reference.confrelid::regclass::text as parent,
           reference.confdeltype as on_delete, checked.roots
    from pg_constraint as reference
    join checked on checked.relation = reference.confrelid
    join pg_class as child on child.oid = reference.conrelid
    where reference.contype = 'f'
      and not exists (
        select 1 from pg_index as index
        where index.indrelid = reference.conrelid and index.indisvalid
          and (index.indpred is null
               or pg_get_expr(index.indpred, index.indrelid) in (
                    select '(' || attname || ' IS NOT NULL)' from pg_attribute
                    where attrelid = reference.conrelid and attnum = any(reference.conkey)))
          and index.indnatts >= cardinality(reference.conkey)
          and (index.indkey::int2[])[0:cardinality(reference.conkey) - 1] @> reference.conkey
          and reference.conkey @> (index.indkey::int2[])[0:cardinality(reference.conkey) - 1])
    order by checked.roots, 3, 1, 2
"""


def test_live_every_reference_to_a_retired_row_has_an_index_led_by_its_columns(watcher_repair_inventory):
    with isolatedPostgres._connect(watcher_repair_inventory.setup_url) as connection:
        rows = connection.execute(_UNINDEXED_SQL, {"parents": list(RETIRED_TABLES),
                                                   "mirrors": list(MIRROR_TABLES)}).fetchall()
    missing = [(list(row["roots"]), f"{row['child']} ({row['columns']}) -> {row['parent']} on delete {row['on_delete']}")
               for row in rows]
    print("REFERENCES WITHOUT A LEADING INDEX:", len(missing))
    for roots, line in missing:
        print(f"   [{', '.join(roots)}] {line}")
    assert [line for _roots, line in missing if line.split(" on delete ")[0] not in EXPLAINED] == []
    assert sorted(set(EXPLAINED) - {line.split(" on delete ")[0] for _roots, line in missing}) == [], \
        "an explained reference that is indexed now leaves the list"


# From 2,000 rows up: below that the planner reads a table of a few pages whole whatever its indexes
# (200 artists read 1,801 attention rows with the index present, 2,000 and 8,000 read one).
_SIZES = (2000, 4000, 8000)


def _rows_read_retiring_one_artist(url, artists, delete=None):
    """Seeds ``artists`` artists that each hold an attention row, a finished enrichment job and a problem naming
    that job, then deletes one of them in a new session and returns the rows that one delete read, by table.
    The deleted artist's own problem names no job: a job a problem still names may not be deleted."""
    with isolatedPostgres._connect(url) as connection:
        library_id = connection.execute("select id from library.libraries order by id limit 1").fetchone()["id"]
        have = connection.execute("select count(*) as total from library.local_artists where artist_key like 'retire-%'"
                                  ).fetchone()["total"]
        connection.execute("""
            with made as (
              insert into library.local_artists (library_id, artist_key, name)
              select %(library_id)s, 'retire-' || number, 'Retire ' || number
              from generate_series(%(first)s::int, %(last)s::int) as number
              returning id, name),
            attention as (
              insert into library.musicbrainz_artist_attention (library_id, local_artist_id, artist_name)
              select %(library_id)s, id, name from made),
            jobs as (
              insert into ops.metadata_enrichment_jobs (library_id, local_artist_id, target_kind, job_kind, reason,
                                                        state, completed_at)
              select %(library_id)s, id, 'artist', 'retire_contract', 'test', 'succeeded', now() from made
              returning id, local_artist_id)
            insert into library.metadata_enrichment_problems (
              library_id, local_artist_id, reason_code, lifecycle_state, safe_display_context, related_job_id,
              observed_at, first_observed_at, last_observed_at)
            select %(library_id)s, local_artist_id, 'musicbrainz_artist_not_found', 'active', 'retire contract', id,
                   now(), now(), now()
            from jobs
        """, {"library_id": library_id, "first": have + 1, "last": artists})
        victim = connection.execute("select id from library.local_artists where artist_key like 'retire-' || '%%' "
                                    "order by id desc limit 1").fetchone()["id"]
        connection.execute("update library.metadata_enrichment_problems set related_job_id = null "
                           "where local_artist_id = %(id)s", {"id": victim})
        connection.commit()
        for table in ("library.local_artists", "library.musicbrainz_artist_attention",
                      "ops.metadata_enrichment_jobs", "library.metadata_enrichment_problems"):
            connection.execute(f"analyze {table}")
        connection.commit()
    # A session of its own for the delete: pg_stat_xact_user_tables also shows the rows a session read in its
    # earlier transactions until the server takes them over, at most once a second, so a seed quicker than
    # that would be counted into the delete. A new session has read nothing, and plans the delete afresh.
    with isolatedPostgres._connect(url) as connection:
        connection.execute(delete or "delete from library.local_artists where id = %(id)s", {"id": victim})
        read = {row["relation"]: int(row["read"]) for row in connection.execute("""
            select schemaname || '.' || relname as relation,
                   coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) as read
            from pg_stat_xact_user_tables
            where coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) > 0
        """).fetchall()}
        connection.rollback()
    return read


def test_live_retiring_one_artist_reads_the_same_rows_at_three_library_sizes(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    fixture.seed(fixture.entry("Row Artist/Row Album/01.flac", album="Row Album"))  # the library exists
    url = fixture.setup_url
    by_size = {artists: _rows_read_retiring_one_artist(url, artists) for artists in _SIZES}
    for artists, read in by_size.items():
        print(f"ROWS READ retiring one artist of {artists}: total {sum(read.values())} {dict(sorted(read.items()))}")
    small, middle, large = (sum(read.values()) for read in by_size.values())
    assert small == middle == large <= 12, by_size


_FINISHED_JOB_TABLES = ("ops.metadata_enrichment_jobs", "library.metadata_enrichment_problems")


@pytest.mark.parametrize("deleted", ["album", "file"])
def test_live_deleting_an_album_or_a_file_reads_no_more_finished_jobs_at_three_sizes(watcher_repair_inventory, deleted):
    """An album's jobs go with the album and a file's measuring job with the file. With finished jobs of the
    whole library present, the delete reads its own jobs, not the table."""
    fixture = watcher_repair_inventory
    fixture.seed(fixture.entry("Row Artist/Row Album/01.flac", album="Row Album"),
                 fixture.entry("Row Artist/Row Album/02.flac", album="Row Album"))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""
            insert into ops.metadata_enrichment_jobs (library_id, local_album_id, target_kind, job_kind, reason,
                                                      state, completed_at)
            select library_id, id, 'album', 'retire_contract', 'test', 'succeeded', now() from library.local_albums""")
        connection.execute("""
            insert into ops.metadata_enrichment_jobs (library_id, local_track_file_id, target_kind, job_kind, reason,
                                                      state, completed_at)
            select tracks.library_id, files.id, 'track_file', 'retire_contract', 'test', 'succeeded', now()
            from library.local_track_files as files join library.local_tracks as tracks on tracks.id = files.track_id""")
        connection.commit()
    delete = {"album": "delete from library.local_albums where %(id)s is not null",
              "file": "delete from library.local_track_files where %(id)s is not null and id = "
                      "(select min(id) from library.local_track_files)"}[deleted]
    by_size = {jobs: _rows_read_retiring_one_artist(fixture.setup_url, jobs, delete) for jobs in _SIZES}
    for jobs, read in by_size.items():
        print(f"ROWS READ deleting one {deleted} beside {jobs} finished jobs: "
              f"{ {table: read.get(table, 0) for table in _FINISHED_JOB_TABLES} } total {sum(read.values())}")
    for table in _FINISHED_JOB_TABLES:
        small, middle, large = (read.get(table, 0) for read in by_size.values())
        assert small == middle == large <= 2, (table, by_size)
