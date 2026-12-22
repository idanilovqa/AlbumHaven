"""The lagging-header marker (0461) on real Postgres: /status reads whether a published artist tree lags from the
running builder's row in library.gallery_header_generations, and the header triggers keep each version's row equal
to the lowest generation its headers hold."""
import threading
import time
from pathlib import Path

from tests.e2e.support import isolatedPostgres
from tests.py.test_gallery_projection_live import prepare
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401  (fixture)

MIGRATION = next(Path(__file__).resolve().parents[2].glob("migrations/postgres/*_mark_lagging_gallery_headers.sql"))
PREVIOUS = "root-gallery-previous"


def _seed(fixture):
    fixture.seed(fixture.entry("Owner/First/one.flac", album="First"),
                 fixture.entry("Other/Second/two.flac", album="Second", artist="Other"),
                 startup_baseline=False)
    prepare(fixture)


def _values(row):
    """A row as a tuple, whatever the connection's row factory."""
    return tuple(row.values()) if isinstance(row, dict) else tuple(row)


def _value(cursor):
    return _values(cursor.fetchone())[0]


def _marker(connection, version=None):
    """(generation, the version's marked builder or None, its marked lowest generation, its headers' lowest
    generation, every version with headers) for the version, the running builder by default."""
    from music_app.services.gallery_projection_postgres import BUILDER_VERSION
    return _values(connection.execute("""
        select state.generation, marker.builder_version, marker.lowest_generation,
          (select min(header.source_generation) from library.gallery_membership_headers header
            where header.library_id = state.library_id and header.builder_version = %(version)s) as lowest,
          (select array_agg(distinct header.builder_version order by header.builder_version)
            from library.gallery_membership_headers header where header.library_id = state.library_id) as versions
        from library.gallery_projection_state state
        left join library.gallery_header_generations marker
          on marker.library_id = state.library_id and marker.builder_version = %(version)s""",
        {"version": version or BUILDER_VERSION}).fetchone())


def _markers(connection):
    return dict(_values(row) for row in connection.execute(
        "select builder_version, lowest_generation from library.gallery_header_generations").fetchall())


def _tree_revision(fixture):
    from music_app.services.gallery_projection_postgres import gallery_projection_context, gallery_tree_revision
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        return gallery_tree_revision(connection, gallery_projection_context(connection))


def _scope_keys(connection):
    return [_values(row)[0] for row in connection.execute(
        "select scope_key from library.gallery_membership_headers order by scope_key").fetchall()]


def test_the_marker_is_set_when_a_header_falls_behind_and_cleared_when_it_catches_up(watcher_repair_inventory):
    from music_app.services.gallery_projection_postgres import BUILDER_VERSION
    fixture = watcher_repair_inventory
    _seed(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        generation, version, lowest_marked, lowest, versions = _marker(connection)
        assert (version, lowest_marked, versions) == (BUILDER_VERSION, generation, [BUILDER_VERSION])
        first, *others = _scope_keys(connection)
        assert others, "the fixture publishes more than one scope"
    published = _tree_revision(fixture)
    assert published == str(generation)

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""update library.gallery_membership_headers set source_generation = 0
            where scope_key = %s""", (first,))
        assert _marker(connection)[2:4] == (0, 0), "one header behind marks the lowest generation"
    assert _tree_revision(fixture) == f"{generation}-behind"

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""update library.gallery_membership_headers set source_generation = %s
            where scope_key = %s""", (generation, first))
        assert _marker(connection)[2:4] == (generation, generation), "the last lagging header caught up"
    assert _tree_revision(fixture) == published

    # Right after catching up, another header lags: the marker is set again, then cleared again.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""update library.gallery_membership_headers set source_generation = 0
            where scope_key = %s""", (others[0],))
        assert _marker(connection)[2:4] == (0, 0), "a header lagging after the catch-up was not marked"
    assert _tree_revision(fixture) == f"{generation}-behind"
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""update library.gallery_membership_headers set source_generation = %s
            where scope_key = %s""", (generation, others[0]))
    assert _tree_revision(fixture) == published

    # A deleted header leaves the marker on the headers that remain.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""update library.gallery_membership_headers set source_generation = 0
            where scope_key = %s""", (first,))
        connection.execute("delete from library.gallery_membership_headers where scope_key = %s", (first,))
        assert _marker(connection)[1:4] == (BUILDER_VERSION, generation, generation)


def test_concurrent_header_writes_leave_the_marker_on_the_lowest_committed_generation(watcher_repair_inventory):
    """Two writers of one library's headers, neither holding the state row: the second waits for the first's
    marker update, then reads the headers the first committed, in either direction of the change."""
    fixture = watcher_repair_inventory
    _seed(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        generation = _marker(connection)[0]
        first, second = _scope_keys(connection)[:2]

    def write_both(target):
        holder = isolatedPostgres._connect(fixture.setup_url)
        waiter = isolatedPostgres._connect(fixture.setup_url)
        errors = []
        try:
            holder.execute("""update library.gallery_membership_headers set source_generation = %s
                where scope_key = %s""", (target, first))
            waiter_pid = _value(waiter.execute("select pg_backend_pid()"))

            def write_second():
                try:
                    waiter.execute("""update library.gallery_membership_headers set source_generation = %s
                        where scope_key = %s""", (target, second))
                    waiter.commit()
                except Exception as error:  # surfaced below
                    errors.append(error)

            thread = threading.Thread(target=write_second)
            thread.start()
            with isolatedPostgres._connect(fixture.setup_url) as observer:
                for _ in range(200):
                    waiting = observer.execute("""select wait_event_type = 'Lock' from pg_stat_activity
                        where pid = %s""", (waiter_pid,)).fetchone()
                    if waiting and _values(waiting)[0]:
                        break
                    time.sleep(0.05)
                else:
                    raise AssertionError("the second writer never waited for the library's state row")
            holder.commit()
            thread.join(30)
            assert not thread.is_alive() and not errors, errors
        finally:
            holder.close()
            waiter.close()
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            marker = _marker(connection)
            assert marker[2] == marker[3], f"the marker kept a generation the headers no longer hold: {marker}"
            return marker[2]

    assert write_both(0) == 0
    assert write_both(generation) == generation


def _publish_as(connection, version, *, generation=None):
    """Headers of another builder version beside the running one's: a copy of each of its headers, under a key of
    that version, with a copy of its entries. Returns the copies' scope keys."""
    rows = connection.execute("""
        insert into library.gallery_membership_headers
          (library_id, scope_key, source_generation, builder_version, revision, view_state, album_count,
           occurrence_count, artist_count)
        select library_id, encode(sha256(convert_to(scope_key || %(version)s, 'UTF8')), 'hex'),
          coalesce(%(generation)s, source_generation), %(version)s, revision, view_state, album_count,
          occurrence_count, artist_count
        from library.gallery_membership_headers where builder_version = %(current)s
        returning scope_key""", {"version": version, "generation": generation, "current": _current()}).fetchall()
    connection.execute("""
        insert into library.gallery_membership_entries
          (library_id, scope_key, artist_id, album_key, artist_sort, artist_display, album_year, album_sort, payload)
        select library_id, encode(sha256(convert_to(scope_key || %(version)s, 'UTF8')), 'hex'), artist_id, album_key,
          artist_sort, artist_display, album_year, album_sort, payload
        from library.gallery_membership_entries entry
        where exists (select 1 from library.gallery_membership_headers header
          where header.scope_key = entry.scope_key and header.builder_version = %(current)s)""",
        {"version": version, "current": _current()})
    return [_values(row)[0] for row in rows]


def _current():
    from music_app.services.gallery_projection_postgres import BUILDER_VERSION
    return BUILDER_VERSION


def test_an_older_builders_header_never_marks_the_running_builders_tree(watcher_repair_inventory):
    """As on a long-lived deployment: a header an older builder published, far behind the generation, sits beside
    the running builder's. It keeps a row of its own version; the running builder's headers and row are untouched."""
    fixture = watcher_repair_inventory
    _seed(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        generation = _marker(connection)[0]
        current = _scope_keys(connection)
        older = _publish_as(connection, "root-gallery-v0", generation=0)
        assert _marker(connection)[1:] == (_current(), generation, generation, sorted(["root-gallery-v0", _current()]))
        assert _markers(connection) == {_current(): generation, "root-gallery-v0": 0}
        assert set(current) <= set(_scope_keys(connection)) and older
    assert _tree_revision(fixture) == str(generation), "an older builder's header marked the running tree behind"


def test_the_running_builders_seed_removes_earlier_versions_headers_with_their_rows(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    _seed(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        generation = _marker(connection)[0]
        current = _scope_keys(connection)
        previous = _publish_as(connection, PREVIOUS)
        assert _value(connection.execute("""select count(*) from library.gallery_membership_entries
            where scope_key = any(%s)""", (previous,))) > 0
        # A builder bump: the running builder has none of its scopes published yet.
        connection.execute("delete from library.gallery_membership_headers where builder_version = %s", (_current(),))
        assert _markers(connection) == {PREVIOUS: generation}
    assert _tree_revision(fixture) == str(generation), "another version's headers never mark the tree behind"

    prepare(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert _marker(connection)[1:] == (_current(), generation, generation, [_current()])
        assert _markers(connection) == {_current(): generation}
        assert sorted(_scope_keys(connection)) == sorted(current)
        for table in ("gallery_membership_entries", "gallery_membership_artists", "gallery_artist_tree_blocks"):
            assert _value(connection.execute(f"""select count(*) from library.{table}
                where scope_key = any(%s)""", (previous,))) == 0, table
    assert _tree_revision(fixture) == str(generation)


def test_a_rollback_to_an_earlier_builder_settles_on_that_builders_headers(watcher_repair_inventory, monkeypatch):
    """A deploy that goes back to an earlier builder: its seed publishes that version's headers and removes the
    later version's, and the marker follows the running builder both ways."""
    from music_app.services import gallery_projection_postgres
    fixture = watcher_repair_inventory
    _seed(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        generation = _marker(connection)[0]
        later = _scope_keys(connection)
    monkeypatch.setattr(gallery_projection_postgres, "BUILDER_VERSION", PREVIOUS)
    prepare(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert _markers(connection) == {PREVIOUS: generation}
        assert _marker(connection, PREVIOUS)[4] == [PREVIOUS]
        assert not set(later) & set(_scope_keys(connection))
    assert _tree_revision(fixture) == str(generation)
    monkeypatch.undo()
    prepare(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert _markers(connection) == {_current(): generation}
        assert sorted(_scope_keys(connection)) == sorted(later)
    assert _tree_revision(fixture) == str(generation)


def test_two_seeds_at_once_leave_one_marker_row_per_version(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    _seed(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        generation = _marker(connection)[0]
        published = _scope_keys(connection)
        _publish_as(connection, PREVIOUS, generation=0)
        connection.execute("delete from library.gallery_membership_headers where builder_version = %s", (_current(),))
    errors = []

    def seed():
        try:
            prepare(fixture)
        except Exception as error:  # surfaced below
            errors.append(error)

    threads = [threading.Thread(target=seed) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(120)
    assert not errors and not any(thread.is_alive() for thread in threads), errors
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert _markers(connection) == {_current(): generation}
        assert sorted(_scope_keys(connection)) == sorted(published)
    assert _tree_revision(fixture) == str(generation)


def test_the_migration_removes_headers_earlier_bumps_left_and_marks_each_version_once(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    _seed(fixture)
    one_time = MIGRATION.read_text(encoding="utf-8").split("-- One-time:", 1)[1]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        generation = _marker(connection)[0]
        assert generation > 0, "the earlier builders published at lower generations"
        current = _scope_keys(connection)
        # As a database the migration finds: headers of two earlier builders, published before the current one
        # (lower generations), and no rows of the marker.
        _publish_as(connection, "root-gallery-older", generation=0)
        _publish_as(connection, PREVIOUS, generation=generation - 1)
        connection.execute("delete from library.gallery_header_generations")
        connection.execute(one_time.split("\n", 1)[1])
        assert _markers(connection) == {_current(): generation}
        assert sorted(_scope_keys(connection)) == sorted(current)
    assert _tree_revision(fixture) == str(generation)


def test_a_header_write_marks_the_library_without_reading_its_albums(watcher_repair_inventory):
    """The triggers' cost per publish is bounded by the library's published scopes, never by its albums: a header
    write reads the headers and the state row, and no table that holds a row per album or artist."""
    fixture = watcher_repair_inventory
    _seed(fixture)
    per_album = ("gallery_membership_entries", "gallery_membership_artists", "gallery_artist_tree_blocks",
                 "local_albums", "local_tracks")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        headers = _scope_keys(connection)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        # Only the write and its triggers in this transaction: the statistics below count all of it.
        connection.execute("""update library.gallery_membership_headers set source_generation = 0
            where scope_key = %s""", (headers[0],))
        reads = dict(_values(row) for row in connection.execute("""
            select relname, coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0)
            from pg_stat_xact_user_tables where schemaname = 'library'
              and relname in ('gallery_membership_headers', 'gallery_projection_state', %s, %s, %s, %s, %s)""",
            per_album).fetchall())
        connection.rollback()
    assert all(not reads.get(table) for table in per_album), reads
    # Finding the written header and the trigger's lowest-generation read: at most every header, twice.
    assert reads.get("gallery_membership_headers", 0) <= 2 * len(headers), reads


def test_a_publication_that_moves_the_headers_generation_stays_a_hot_update(watcher_repair_inventory):
    """No index of the headers names source_generation, so moving it (every publication) is a HOT update: the
    rows a publication writes find one header version by key, never the dead versions a non-HOT update leaves
    behind (a whole-scope rewrite read about six header rows per artist with such an index)."""
    fixture = watcher_repair_inventory
    _seed(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        indexed = [_values(row)[0] for row in connection.execute("""
            select indexdef from pg_catalog.pg_indexes
            where schemaname = 'library' and tablename = 'gallery_membership_headers'""").fetchall()]
        assert indexed and not any("source_generation" in definition for definition in indexed), indexed
        headers = len(_scope_keys(connection))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.gallery_membership_headers set source_generation = source_generation + 1")
        updated, hot = _values(connection.execute("""
            select n_tup_upd, n_tup_hot_upd from pg_catalog.pg_stat_xact_user_tables
            where schemaname = 'library' and relname = 'gallery_membership_headers'""").fetchone())
        connection.rollback()
    assert (updated, hot) == (headers, headers)

