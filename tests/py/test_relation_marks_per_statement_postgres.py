"""0495: the album, track, file and featured-artist triggers mark a statement's albums once, not once a row.

The marks must be exactly the per-row triggers' marks (0108) for the same statements, and a statement of many
rows must read each of its albums a fixed number of times whatever plans the session made earlier."""

from __future__ import annotations

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401

# 0108's per-row triggers (0321's file updates stay per statement in both forms).
PER_ROW_TRIGGERS = """
drop trigger local_albums_relation_dirty on library.local_albums;
drop trigger local_albums_relation_dirty_update on library.local_albums;
drop trigger local_albums_relation_dirty_delete on library.local_albums;
create trigger local_albums_relation_dirty after insert or update or delete on library.local_albums
  for each row execute function library.capture_relation_album_changes();
drop trigger local_tracks_relation_dirty on library.local_tracks;
drop trigger local_tracks_relation_dirty_update on library.local_tracks;
drop trigger local_tracks_relation_dirty_delete on library.local_tracks;
create trigger local_tracks_relation_dirty after insert or update or delete on library.local_tracks
  for each row execute function library.capture_relation_album_changes();
drop trigger local_files_relation_dirty on library.local_track_files;
drop trigger local_files_relation_dirty_delete on library.local_track_files;
create trigger local_files_relation_dirty after insert or delete on library.local_track_files
  for each row execute function library.capture_relation_album_changes();
drop trigger local_featured_relation_dirty on library.local_album_featured_artists;
drop trigger local_featured_relation_dirty_update on library.local_album_featured_artists;
drop trigger local_featured_relation_dirty_delete on library.local_album_featured_artists;
create trigger local_featured_relation_dirty after insert or update or delete on library.local_album_featured_artists
  for each row execute function library.capture_relation_album_changes();
"""

# Twenty albums (more than the handful a statement marks album by album) and three (fewer), by fixed ids so both
# forms write the same rows. Each statement is one the triggers must mark.
_FIRST = 9_100_000
STATEMENTS = (
    """insert into library.local_artists (id, library_id, artist_key, name) overriding system value
       select %(first)s + n, %(library)s, 'marks-' || n, 'Marks ' || n from generate_series(1, 23) n""",
    """insert into library.local_albums (id, library_id, artist_id, album_key, title) overriding system value
       select %(first)s + n, %(library)s, %(first)s + n, 'marks-' || n || '::album', 'Album ' || n
       from generate_series(1, 20) n""",
    """insert into library.local_albums (id, library_id, artist_id, album_key, title) overriding system value
       select %(first)s + n, %(library)s, %(first)s + n, 'marks-' || n || '::album', 'Album ' || n
       from generate_series(21, 23) n""",
    # An album with rows in the Series tree is marked for it; the others are not.
    """insert into library.series_tree_albums (library_id, album_id, series_mbid, categories)
       values (%(library)s, %(first)s + 2, '00000000-0000-4000-8000-000000000001', array['studio'])""",
    """insert into library.local_tracks (id, library_id, album_id, artist_id, track_key, title) overriding system value
       select %(first)s + n, %(library)s, case when n = 23 then null else %(first)s + n end, %(first)s + n,
              'marks-' || n || '::track', 'Track ' || n from generate_series(1, 23) n""",
    """insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind)
       select %(library)s, %(first)s + n, %(first)s + n, 'owner' from generate_series(1, 20) n""",
    """insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind)
       select %(library)s, %(first)s + n, %(first)s + n, 'owner' from generate_series(21, 22) n""",
    # A changed key journals both keys; an unchanged row marks nothing.
    """update library.local_albums set album_key = album_key || '::renamed', title = title || ' (renamed)'
       where id between %(first)s + 1 and %(first)s + 12""",
    "update library.local_albums set title = title where id between %(first)s + 13 and %(first)s + 23",
    "update library.local_albums set title = 'One' where id = %(first)s + 22",
    # Tracks that move to another album mark both albums.
    """update library.local_tracks set album_id = %(first)s + 20
       where id between %(first)s + 1 and %(first)s + 10""",
    "update library.local_tracks set title = 'Retitled' where id = %(first)s + 21",
    """update library.local_album_featured_artists set featured_kind = 'featured_member'
       where album_id between %(first)s + 1 and %(first)s + 15""",
    "delete from library.local_album_featured_artists where album_id between %(first)s + 5 and %(first)s + 18",
    "delete from library.local_tracks where id between %(first)s + 11 and %(first)s + 19",
    "delete from library.local_tracks where id = %(first)s + 23",
    "delete from library.local_albums where id between %(first)s + 11 and %(first)s + 19",
)

MARKS = {
    "relation": """select album_id, array(select unnest(album_keys) order by 1) as keys, first_inventory_revision,
                          first_gallery_generation
                   from library.local_relation_dirty_albums where library_id = %(library)s order by 1""",
    "problematic": "select album_id from library.problematic_index_dirty_albums where library_id = %(library)s order by 1",
    "series": "select album_id from library.series_tree_dirty_albums where library_id = %(library)s order by 1",
}


def _marks_after_each_statement(connection, library):
    """The three mark tables after each statement, starting from none. Rolled back by the caller."""
    parameters = {"library": library, "first": _FIRST}
    for table in ("local_relation_dirty_albums", "problematic_index_dirty_albums", "series_tree_dirty_albums"):
        connection.execute(f"delete from library.{table} where library_id = %(library)s", parameters)
    seen = []
    for statement in STATEMENTS:
        connection.execute(statement, parameters)
        seen.append({name: [tuple(row.values()) for row in connection.execute(query, parameters).fetchall()]
                     for name, query in MARKS.items()})
    return seen


def test_live_a_statement_marks_the_albums_the_per_row_triggers_marked(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    fixture.seed(fixture.entry("Row Artist/Row Album/01.flac", album="Row Album"))  # the library exists
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        library = connection.execute("select id from library.libraries order by id limit 1").fetchone()["id"]
        per_statement = _marks_after_each_statement(connection, library)
        connection.rollback()
        connection.execute(PER_ROW_TRIGGERS)
        per_row = _marks_after_each_statement(connection, library)
        connection.rollback()
    for statement, ours, theirs in zip(STATEMENTS, per_statement, per_row):
        assert ours == theirs, statement
    final = per_statement[-1]
    series = [row[0] for row in final["series"]]
    assert _FIRST + 2 in series and _FIRST + 1 not in series, "the album with rows in the tree, not one without"
    assert 0 in [row[0] for row in final["relation"]], "a track without an album journals album zero"
    assert (0,) not in final["problematic"], "and marks no album for Problematic Files"
    renamed = next(row for row in per_statement[7]["relation"] if row[0] == _FIRST + 1)
    assert renamed[1] == ["marks-1::album", "marks-1::album::renamed"]


_SIZES = (2000, 4000, 8000)


def _albums_read_by_one_featured_insert(url, library, size, row_by_row=False):
    """A session first marks one album while the library is small, so it holds the plans of that moment (as a
    session that began on an empty library does); then ``size`` albums get a featured artist, in one statement
    or one statement an album."""
    tag = f"{'rows' if row_by_row else 'once'}-{size}"
    with isolatedPostgres._connect(url) as connection:
        parameters = {"library": library, "tag": tag, "size": size}
        for _ in range(6):  # past the executions after which a session settles on a kept plan
            connection.execute("select library.mark_relation_album_dirty(%(library)s, "
                               "(select min(id) from library.local_albums where library_id = %(library)s))", parameters)
        connection.execute("""insert into library.local_artists (library_id, artist_key, name)
            select %(library)s, %(tag)s || '-' || n, %(tag)s || ' ' || n from generate_series(1, %(size)s) n""",
                           parameters)
        connection.execute("""insert into library.local_albums (library_id, artist_id, album_key, title)
            select library_id, id, artist_key || '::album', name from library.local_artists
            where library_id = %(library)s and artist_key like %(tag)s || '-%%'""", parameters)
        read = "select coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) as read from pg_stat_xact_user_tables " \
               "where schemaname = 'library' and relname = 'local_albums'"
        albums = connection.execute("""select id, artist_id from library.local_albums
            where library_id = %(library)s and album_key like %(tag)s || '-%%' order by id""", parameters).fetchall()
        before = connection.execute(read).fetchone()["read"]
        if row_by_row:
            with connection.cursor() as cursor:
                cursor.executemany(
                    "insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind) "
                    "values (%s, %s, %s, 'owner')", [(library, album["id"], album["artist_id"]) for album in albums])
        else:
            connection.execute("""insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind)
                select library_id, id, artist_id, 'owner' from library.local_albums
                where library_id = %(library)s and album_key like %(tag)s || '-%%'""", parameters)
        after = connection.execute(read).fetchone()["read"]
        marked = connection.execute("""select count(*) as total from library.local_relation_dirty_albums dirty
            join library.local_albums albums on albums.id = dirty.album_id
            where dirty.library_id = %(library)s and albums.album_key like %(tag)s || '-%%'""", parameters).fetchone()["total"]
        connection.rollback()
    assert marked == size
    return after - before


def test_live_featured_artists_of_many_albums_in_one_statement_read_each_album_a_fixed_number_of_times(
        watcher_repair_inventory):
    """Per row, the kept plan read the whole albums table for each featured artist: 112 million rows at 15,000
    albums. Per statement each album is read three times: by the insert's own scan of its albums, by the row's
    foreign key and by the marks' lookup of its key."""
    fixture = watcher_repair_inventory
    fixture.seed(fixture.entry("Row Artist/Row Album/01.flac", album="Row Album"))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        library = connection.execute("select id from library.libraries order by id limit 1").fetchone()["id"]
    by_size = {size: _albums_read_by_one_featured_insert(fixture.setup_url, library, size) for size in _SIZES}
    for size, read in by_size.items():
        print(f"ALBUM ROWS READ inserting {size} featured artists in one statement: {read} ({read / size:.2f} an album)")
    for size, read in by_size.items():
        assert read <= 3 * size + 100, by_size


def test_live_featured_artists_saved_row_by_row_read_each_album_a_fixed_number_of_times(watcher_repair_inventory):
    """A save that writes one row a statement goes album by album through library.mark_relation_album_dirty. Its
    lookups are planned by key only, so the plans of a session that began on a tiny library read one album each."""
    fixture = watcher_repair_inventory
    fixture.seed(fixture.entry("Row Artist/Row Album/01.flac", album="Row Album"))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        library = connection.execute("select id from library.libraries order by id limit 1").fetchone()["id"]
    by_size = {size: _albums_read_by_one_featured_insert(fixture.setup_url, library, size, row_by_row=True)
               for size in _SIZES}
    for size, read in by_size.items():
        print(f"ALBUM ROWS READ inserting {size} featured artists row by row: {read} ({read / size:.2f} an album)")
    for size, read in by_size.items():
        assert read <= 2 * size + 100, by_size
