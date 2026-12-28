"""A bulk scan save refreshes the planner's statistics in its own transaction (migration 0486), so its reads grow with
the library and not with its square. Judged by rows read, through the app's own save on real Postgres."""
from concurrent.futures import ThreadPoolExecutor
import logging
import re

import pytest

from music_app.services import bulk_save_statistics as statistics
from tests.e2e.support import isolatedPostgres
from tests.py import test_edits_always_save_postgres as edits
from tests.py.test_edits_always_save_postgres import library  # noqa: F401
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401

FUNCTION = "library.analyze_bulk_scan_save_tables()"
TABLES = ("local_artists", "local_albums", "local_album_featured_artists", "local_tracks", "local_track_files",
          "local_relation_dirty_albums", "musicbrainz_artist_attention")
# What the save compares and writes a page at a time; no save refreshes their statistics.
PAGED_TABLES = ("local_relation_album_facts", "local_relation_projection_entries", "local_relation_compatibility_entries",
                "gallery_membership_entries", "gallery_membership_artists")
# After the artists, the first 300 and all albums, the first 300 and all credits, and the first batch of tracks and of
# files: the save writes those in batches of _PIPELINE_BATCH_SIZE, so "the first batch" is the first 1,000 rows.
MOST_REFRESHES = 7
# With at most 300 albums and credits each of the two is written in one part: one refresh each, not two.
REFRESHES_UNDER_FIRST_STEP = 5


@pytest.fixture
def still_library(library):  # noqa: F811
    """The server's own analyze off: it would change what the planner knows between two saves."""
    _on_tables(library, "set (autovacuum_enabled = false)")
    yield library
    _on_tables(library, "reset (autovacuum_enabled)")


def _run(fixture, *statements):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for statement in statements:
            connection.execute(statement)


def _on_tables(fixture, change):
    _run(fixture, *(f"alter table library.{table} {change}" for table in (*TABLES, *PAGED_TABLES)))


def _analyzes(fixture):
    """Analyzes per table so far, through the function or not. The save's backend stays in the app's pool and may hold
    its counters back for seconds; one that has exited has flushed them."""
    from music_app.services import postgres_connections

    postgres_connections.close_pools()
    return {row["relname"]: row["analyze_count"] for row in edits._rows(
        fixture, "select relname, analyze_count from pg_stat_user_tables where schemaname = 'library' and relname = any(%s)",
        (list(TABLES),))}


def _entries(fixture, albums, title="Title", tracks=1):
    """The fixture's album and `albums` albums of `tracks` tracks, each by its own artist."""
    entries = list(fixture.tracks)
    for number in range(albums):
        artist, album = f"Bulk Artist {number:05}", f"Bulk Album {number:05}"
        for track in range(1, tracks + 1):
            entry = fixture.entry(f"{artist}/{album}/{track:02}.flac", artist=artist, album=album)
            entries.append({**entry, "album_artist": artist, "title": f"{title} {number:05}"})
    return entries


def _save(fixture, entries, *, before_commit=None, **options):
    """A full scan's save on a connection of its own; the rows its transaction read."""
    from music_app.services import postgres_connections

    postgres_connections.close_pools()
    rows = []

    def last(connection):
        rows.append(int(connection.execute(
            """select sum(coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0)) as read
               from pg_stat_xact_user_tables where schemaname = 'library'""").fetchone()["read"]))
        if before_commit is not None:
            before_commit(connection)

    fixture.adapter.save_snapshot({entry["path"]: entry for entry in entries}, "watcher-repair", 2.0, before_commit=last,
                                  observed_library_root_ids={root["id"] for root in fixture.roots}, **options)
    return rows[0]


def _by_table(seen):
    """A `before_commit` that adds the rows the save's transaction read from each library table to `seen`."""
    def read(connection):
        seen.append({row["relname"]: int(row["read"]) for row in connection.execute(
            """select relname, coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) as read
               from pg_stat_xact_user_tables where schemaname = 'library'""").fetchall()})
    return read


def _saved_paths(fixture):
    return {row["private_path"] for row in edits._rows(fixture, "select private_path from library.local_track_files")}


def _roles(fixture):
    """The app role, and the role the app connects as where that is a member of it with grants of its own."""
    return sorted({"album_haven_app", isolatedPostgres._database_role(fixture.runtime_url)})


def _without_function(fixture, right):
    """Statements that take the function, or the right to run it, from the app, and those that give it back."""
    if right == "function missing":
        return ([f"alter function {FUNCTION} rename to analyze_bulk_scan_save_tables_away"],
                ["alter function library.analyze_bulk_scan_save_tables_away() rename to analyze_bulk_scan_save_tables"])
    return tuple([f'{change} execute on function {FUNCTION} {word} "{role}"' for role in _roles(fixture)]
                 for change, word in (("revoke", "from"), ("grant", "to")))


def _know_one_album(fixture, state):
    if state == "analyzed at one album":
        isolatedPostgres.settle_maintenance(fixture.setup_url)


def _start_over(fixture):
    """The fixture's own start: an empty library without statistics, then its one album."""
    from music_app.services import postgres_connections
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore

    isolatedPostgres.quiesce_background_executors()
    postgres_connections.close_pools()
    isolatedPostgres.reset_to_prepared_baseline(fixture.setup_url, fixture.runtime_url)
    _on_tables(fixture, "set (autovacuum_enabled = false)")
    PostgresLibraryRootSettingsStore(fixture.config).save_settings({
        "main_library_roots": [fixture.roots[0]], "hoarding_library_roots": [fixture.roots[1]], "new_arrivals_roots": []})
    fixture.seed(*fixture.tracks)


@pytest.mark.parametrize("state", ["never analyzed", "analyzed at one album"])
def test_live_a_first_scan_reads_a_fixed_number_of_rows_per_album(still_library, state, record_property):
    """2,000 albums read 8.2 million rows (never analyzed) and 74 million (analyzed at one album) before 0486."""
    _know_one_album(still_library, state)
    before = _analyzes(still_library)
    tables = []
    smaller = _save(still_library, _entries(still_library, 1_000), before_commit=_by_table(tables))
    refreshes = {table: count - before[table] for table, count in _analyzes(still_library).items()}

    # The same library again from one album, twice as large.
    _start_over(still_library)
    _know_one_album(still_library, state)
    before = _analyzes(still_library)
    larger = _save(still_library, _entries(still_library, 2_000), before_commit=_by_table(tables))
    larger_refreshes = {table: count - before[table] for table, count in _analyzes(still_library).items()}

    print(f"first scan, {state}: {smaller} rows read at 1,000 albums, {larger} at 2,000; refreshes {refreshes}")
    record_property("rows_read_at_1000_and_2000_albums", f"{smaller} {larger}")
    # Measured (run 51551783736): 906,054 and 1,008,074 rows never analyzed, 912,096 and 1,016,112 analyzed at one
    # album. The budgets are the larger of the two plus about 10%.
    assert smaller <= 1_000_000
    further = sorted(((rows - tables[0].get(table, 0), table) for table, rows in tables[1].items()), reverse=True)
    assert larger - smaller <= 115 * 1_000, (
        "each further album costs a fixed number of rows; the further 1,000 albums by table: "
        + ", ".join(f"{table} {rows}" for rows, table in further if rows))
    assert set(refreshes.values()) == {MOST_REFRESHES}
    assert larger_refreshes == refreshes, "a library twice as large is refreshed as often"
    assert len(_saved_paths(still_library)) == 2_003


@pytest.mark.parametrize("first_save", ["refreshed", "could not refresh"])
def test_live_a_rescan_before_the_servers_analyze_reads_a_fixed_number_of_rows_per_album(
        still_library, first_save, record_property):
    """1,000 albums read a billion rows in 97 s before 0486: the gallery statement met tables without statistics.
    A library saved by a refreshing save is known to the planner; one saved without (an older version's, or a save
    that lacked the right) is refreshed by its rescan."""
    away, back = _without_function(still_library, "function missing") if first_save == "could not refresh" else ((), ())
    _run(still_library, *away)
    try:
        _save(still_library, _entries(still_library, 1_000))
    finally:
        _run(still_library, *back)
    edits._finish_live_reconciliation(still_library.config)
    before = _analyzes(still_library)

    rows = _save(still_library, _entries(still_library, 1_000, "New Title"))

    refreshes = {count - before[table] for table, count in _analyzes(still_library).items()}
    print(f"rescan before the server's analyze, first save {first_save}: {rows} rows read at 1,000 albums")
    record_property("rows_read_at_1000_albums", str(rows))
    # Measured (run 51551783736): 161,517 rows after a refreshing first save, 150,509 after one that could not.
    assert rows <= 178 * 1_000
    assert refreshes == ({0} if first_save == "refreshed" else {MOST_REFRESHES})


@pytest.mark.parametrize("known", ["every other table", "every table"])
def test_live_a_rescan_with_statistics_older_than_the_rows_reads_a_fixed_number_of_rows_per_album(
        still_library, known, record_property):
    """The server may analyze a table while it holds a row or two and not again before the next scan: the planner
    then takes it for tiny. Two statements read theirs whole for every album: 501,501 rows of the separation marks,
    1,003,002 of the album facts."""
    if known == "every table":
        _know_one_album(still_library, "analyzed at one album")
    else:  # those whose automatic analyze the tests above leave on
        _run(still_library, *(f"analyze library.{row['tablename']}" for row in edits._rows(
            still_library, "select tablename from pg_tables where schemaname = 'library'")
            if row["tablename"] not in (*TABLES, *PAGED_TABLES)))
    _save(still_library, _entries(still_library, 1_000))
    edits._finish_live_reconciliation(still_library.config)
    tables = []

    rows = _save(still_library, _entries(still_library, 1_000, "New Title"), before_commit=_by_table(tables))

    print(f"rescan, {known} analyzed at one album: {rows} rows read at 1,000 albums")
    record_property("rows_read_at_1000_albums", str(rows))
    assert rows <= 178 * 1_000, sorted(tables[0].items(), key=lambda table: -table[1])[:4]


def test_live_a_rescan_reads_as_many_rows_per_album_in_a_larger_library(still_library, record_property, caplog):
    """A page compared by a join read the whole stored table again without statistics: with twice the pages and twice
    the table, four times the rows. One library size cannot show that."""
    read = {}
    for albums in (1_000, 4_000):
        _start_over(still_library)
        _save(still_library, _entries(still_library, albums))
        edits._finish_live_reconciliation(still_library.config)
        with caplog.at_level("INFO", logger="music_app.services.scan_cache_persistence"):
            read[albums] = _save(still_library, _entries(still_library, albums, "New Title"))
    print(f"rescan, never analyzed: {read} rows read by albums")
    record_property("rows_read_at_1000_and_4000_albums", f"{read[1_000]} {read[4_000]}")
    assert read[4_000] <= 4 * read[1_000] * 1.1, read
    # The publication's own line says how long it held the lock, and for what.
    line = [record.getMessage() for record in caplog.records if "Library publication files=" in record.getMessage()][-1]
    print(line)
    times = {name: int(ms) for name, ms in re.findall(r"(\w+)_ms=(\d+)", line)}
    parts = [times[name] for name in ("facts", "entries", "search_tables", "gallery")]
    assert all(parts[:3]) and sum(parts) <= times["lock_held"], line


@pytest.mark.parametrize("albums, refreshed", [(497, False), (498, True)])
def test_live_only_a_save_above_the_bulk_size_refreshes(still_library, albums, refreshed):
    """With the fixture's three tracks: 500 tracks save as before, 501 are a bulk save."""
    before = _analyzes(still_library)
    _save(still_library, _entries(still_library, albums))
    assert (_analyzes(still_library) != before) is refreshed


def test_live_a_bulk_save_of_few_albums_refreshes_once_per_table_written(still_library):
    """200 albums of three tracks: 603 tracks make it a bulk save; its 201 albums and their credits stay under the
    first step of 300, so each is refreshed once."""
    before = _analyzes(still_library)
    _save(still_library, _entries(still_library, 200, tracks=3))
    refreshes = {count - before[table] for table, count in _analyzes(still_library).items()}
    assert refreshes == {REFRESHES_UNDER_FIRST_STEP}
    assert len(_saved_paths(still_library)) == 603


def test_live_a_save_of_named_files_never_refreshes(still_library):
    entries = _entries(still_library, 600)
    before = _analyzes(still_library)
    _save(still_library, entries, publish_paths={entry["path"] for entry in entries})
    assert _analyzes(still_library) == before
    assert len(_saved_paths(still_library)) == 603


@pytest.mark.parametrize("right", ["function missing", "execute not granted"])
def test_live_a_bulk_save_without_the_right_succeeds_with_one_logged_line(still_library, right, caplog):
    away, back = _without_function(still_library, right)
    before = _analyzes(still_library)
    _run(still_library, *away)
    try:
        with caplog.at_level(logging.WARNING, logger=statistics.__name__):
            _save(still_library, _entries(still_library, 600))
    finally:
        _run(still_library, *back)
    assert len(_saved_paths(still_library)) == 603
    assert _analyzes(still_library) == before
    assert len([record for record in caplog.records if record.name == statistics.__name__]) == 1


def test_live_small_saves_refresh_nothing_and_read_what_they_read_without_the_function(still_library, record_property):
    """A save of one named file, the watcher's save of one file and a tag edit, beside 600 other albums: the same
    rows with the function and without it. Each is measured in the second round of edits of a library built the same
    way, because a later round reads more: the named-file save 88 rows more of gallery_membership_entries per round
    (runs 51516711178 and 51537035752)."""
    library = still_library  # noqa: F811
    first_tracks = list(library.tracks)

    def read(round_number):
        rows = {}
        changed = {**library.tracks[0], "title": f"Title {round_number}"}
        library.tracks = [changed, *library.tracks[1:]]
        rows["one named file"] = _save(library, [*library.tracks, *others], publish_paths={changed["path"]})
        edits._finish_live_reconciliation(library.config)
        for what, act in (
            ("watcher", lambda: library.adapter.persist_targeted_inventory_mutation(
                root_id="repair-main", active_file_entries={changed["path"]: {**changed, "title": f"Watched {round_number}"}})),
            ("tag edit", lambda: edits._rename(library, f"Renamed {round_number}")),
        ):
            earlier = edits._rows_read(library)
            act()
            rows[what] = sum(edits._rows_read(library).values()) - sum(earlier.values())
            edits._finish_live_reconciliation(library.config)
        return rows

    def second_round(right):
        _save(library, _entries(library, 600))
        edits._finish_live_reconciliation(library.config)
        isolatedPostgres.settle_maintenance(library.setup_url)
        before = _analyzes(library)
        away, back = _without_function(library, right) if right else ((), ())
        _run(library, *away)
        try:
            read(1)  # the first edit of a fresh library also writes what later ones find
            rows = read(2)
        finally:
            _run(library, *back)
        assert _analyzes(library) == before
        return rows

    others = _entries(library, 600)[3:]
    with_function = second_round(None)
    library.tracks = first_tracks
    _start_over(library)
    without = second_round("function missing")

    print(f"small saves, rows read: {without} without the function, {with_function} with it")
    record_property("small_saves_rows_read", str(with_function))
    assert with_function == without


def test_live_a_bulk_save_neither_waits_for_nor_blocks_other_sessions(still_library):
    """ANALYZE's lock is held until the commit: readers and writers pass it, and a table another session holds (a
    concurrent index build takes this lock) is left out, not waited for."""
    passed = []

    def beside(_connection):
        with isolatedPostgres._connect(still_library.runtime_url) as other:
            for table in TABLES[:5]:
                other.execute(f"select 1 from library.{table} limit 1")
                other.execute(f"lock table library.{table} in row exclusive mode nowait")
                passed.append(table)

    before = _analyzes(still_library)
    with isolatedPostgres._connect(still_library.setup_url) as builder, ThreadPoolExecutor(1) as saves:
        builder.execute("lock table library.local_albums in share update exclusive mode")
        save = saves.submit(_save, still_library, _entries(still_library, 600), before_commit=beside)
        try:
            save.result(timeout=120)
        finally:
            builder.rollback()  # ends a save that does wait
    after = _analyzes(still_library)
    assert passed == list(TABLES[:5])
    assert after["local_albums"] == before["local_albums"]
    assert after["local_tracks"] == before["local_tracks"] + MOST_REFRESHES


def test_live_the_function_is_the_migrators_and_only_the_app_may_run_it(library):  # noqa: F811
    row = edits._rows(library, """
        select pg_get_userbyid(p.proowner) = current_user as migrators, p.prosecdef, p.proconfig, p.pronargs,
               array(select distinct case when acl.grantee = 0 then 'public' else pg_get_userbyid(acl.grantee) end
                     from aclexplode(p.proacl) acl where acl.grantee <> p.proowner) as may_run,
               array(select c.relname::text from pg_class c
                     where c.relnamespace = p.pronamespace and c.relkind = 'r' and c.relowner <> p.proowner
                       and c.relname = any(%s)) as tables_of_another_owner
        from pg_proc p where p.oid = %s::regprocedure""", (list(TABLES), FUNCTION))[0]
    assert row["migrators"] is True and row["prosecdef"] is True and row["pronargs"] == 0
    assert row["proconfig"] == ["search_path=pg_catalog, pg_temp"]
    assert "album_haven_app" in row["may_run"] and set(row["may_run"]) <= set(_roles(library))
    assert row["tables_of_another_owner"] == [], "the owner of the function must own each table to analyze it"
    with isolatedPostgres._connect(library.runtime_url) as app:
        assert app.execute("select has_table_privilege(current_user, 'library.local_tracks', 'maintain') as maintain"
                           if app.info.server_version >= 170000 else "select false as maintain").fetchone()["maintain"] is False
        app.execute(f"select {FUNCTION}")


class _Connection:
    def __init__(self, known_tracks=-1.0, allowed=True):
        self.answer, self.statements = {"known_tracks": known_tracks, "allowed": allowed}, []

    def execute(self, sql, _params=None):
        self.statements.append(sql)
        return self

    def fetchone(self):
        return self.answer


@pytest.mark.parametrize("tracks, known, whole, statements", [
    (500, -1.0, True, 0), (501, -1.0, True, 1), (501, 125.0, True, 1), (500_000, 125_000.0, True, 1),
    (500_000, 1.0, False, 0),
])
def test_a_save_asks_about_its_statistics_at_most_once(tracks, known, whole, statements):
    connection = _Connection(known)
    save = statistics.BulkSaveStatistics(connection, tracks, whole_snapshot=whole)
    assert len(connection.statements) == statements
    refreshed = tracks > 500 and whole and tracks > 4 * known
    list(save.parts([{}] * 10_000, first=statistics.FIRST_REFRESH_ROWS))
    assert len(connection.statements) - statements == (2 if refreshed else 0)


def test_a_bulk_save_refreshes_after_its_first_rows_and_after_all():
    connection = _Connection()
    save = statistics.BulkSaveStatistics(connection, 501, whole_snapshot=True)
    rows = [{"row": number} for number in range(1_000)]
    seen = [(len(part), len(connection.statements) - 1) for part in save.parts(rows, first=300)]
    assert seen == [(300, 0), (700, 1)] and len(connection.statements) == 3
    assert [len(part) for part in save.parts(rows)] == [1_000]
    assert [len(part) for part in save.parts(rows[:300], first=300)] == [300], "no second part, no second refresh"
    assert len(connection.statements) == 5
    assert list(save.parts([])) == [], "nothing written, nothing refreshed"


def test_the_first_batch_of_tracks_and_files_is_the_first_thousand_rows():
    from music_app.services import scan_cache_persistence as persistence

    done = []
    connection = _Connection()
    rows = [{"row": number} for number in range(2_500)]
    persistence._execute_set_based_batches(connection, "select 1", rows, lambda: done.append(len(connection.statements)))
    assert persistence._PIPELINE_BATCH_SIZE == 1_000 and done == [1] and len(connection.statements) == 3
