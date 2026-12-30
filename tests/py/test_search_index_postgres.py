"""The stored search rows (migration 0902) answer a search exactly as the live statement does.

Search decided on every search which tracks of every candidate album count and read every title and file name
of the library. The rows keep that per album. These live cases hold the rows to the live statement's answer,
row for row and field for field, after the backfill and after each kind of change, and count that a search
answered from the rows reads no track and no file, however many albums it matches."""
from __future__ import annotations

import json
import re
import statistics
import time

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _dedicated_database_urls_or_skip,
    watcher_repair_inventory,
)
from tests.py.test_search_alias_maps_postgres import _nodes, _rows_read
from tests.py.test_search_file_name_match_postgres import NAMED_ARTIST
from tests.py.test_search_file_name_match_postgres import _seed as _seed_calibration_library

# Found by: an album title, an artist, a credit only, a track title, a file name with and without its
# extension, a compilation's track artist, a hidden track's title (found by neither), one and two letters,
# nothing at all.
QUERIES = [
    "first record", "amberline", "guest", "zebra", "quagga", "01 quagga", "quagga.flac", "alpha tune", "alpha",
    "gathering", "hiddenword", "onlyhidden", "staleword", "stalefile", "q", "z", "zz", "e", "re", "nothing here",
]


# A file is stale by its scan cache's own mark: scan_cache_stale is generated from it.
# A track is named by its file, which the seed names; what the scan makes of a tag is not this test's to assume.
_TRACK_OF_FILE = "select track_id from library.local_track_files where private_path like %s"
_MARK_FILE_STALE = (
    "update library.local_track_files set metadata = jsonb_set(jsonb_set(coalesce(metadata, '{}'::jsonb), "
    "'{scan_cache}', coalesce(metadata -> 'scan_cache', '{}'::jsonb)), '{scan_cache,stale}', %s::jsonb) "
    "where private_path like %s"
)


@pytest.fixture
def library(watcher_repair_inventory):
    from music_app.services import library_browse_postgres as browse
    from music_app.services import relation_projection_postgres as relations
    from music_app.services import search_index

    fixture = watcher_repair_inventory
    entries = []
    for path, album_artist, artist, album, title, exception in (
        ("Amberline/First/01 quagga.flac", "Amberline", "Amberline", "First Record", "Zebra Song", None),
        ("Amberline/First/02 plain.flac", "Amberline", "Amberline feat. Guest", "First Record", "Second Song", None),
        ("Amberline/First/03 talk.flac", "Amberline", "Amberline", "First Record", "Hiddenword Talk", "interview"),
        ("Amberline/Second/01 other.flac", "Amberline", "Amberline", "Second Record", "Other Song", None),
        ("Amberline/Talks/01 only.flac", "Amberline", "Amberline", "Talks", "Onlyhidden Speech", "interview"),
        ("Various/Gathering/01 a.flac", "Various Artists", "Alpha", "Gathering", "Alpha Tune", None),
        ("Various/Gathering/02 b.flac", "Various Artists", "Beta", "Gathering", "Beta Tune", None),
        ("Alpha/Alone/01 solo.flac", "Alpha", "Alpha", "Alpha Alone", "Solo Tune", None),
        ("Gone/Left/01 stalefile.flac", "Gone", "Gone", "Left Behind", "Staleword Song", None),
    ):
        entry = fixture.entry(path, artist=artist, album=album, exception=exception)
        entry["album_artist"] = album_artist
        entry["title"] = title
        entries.append(entry)
    fixture.seed(*entries)
    assert relations.ensure_relation_projection_ready(fixture.config, connect=isolatedPostgres._connect).get("ready")
    # The album whose files are only stale: a missing album.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute(
            _MARK_FILE_STALE,
            ("true", "%stalefile%"),
        ).rowcount == 1
    fixture.repository = browse.PostgresLibraryBrowseRepository({**fixture.config, search_index.ENABLED_KEY: "1"})
    search_index._maintain(fixture.repository)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        state = connection.execute(
            """select state.status, state.done_albums,
                      (select count(*) from library.local_albums albums where albums.library_id = state.library_id) as albums
               from library.search_index_state state"""
        ).fetchone()
        assert state["status"] == "ready" and state["done_albums"] == state["albums"] >= 1, state
        assert connection.execute("select count(*) as marks from library.search_index_dirty_albums").fetchone()["marks"] == 0
    return fixture


def _search_rows(fixture, query, *, from_rows):
    """A search's rows as the statement returns them, in its order, from the stored rows or the live tables."""
    from music_app.services import library_browse_postgres as browse
    from music_app.services import search_index

    built = []
    original = browse._search_preview_sql

    def recording(*args, **kwargs):
        built.append(bool(kwargs.get("use_search_index")))
        return original(*args, **kwargs)

    browse._search_preview_sql = recording
    try:
        with isolatedPostgres._connect(fixture.runtime_url) as connection, search_index.answering(from_rows):
            rows = fixture.repository._load_search_rows(query, browse._root_sidebar_view_state({}), connection=connection)
    finally:
        browse._search_preview_sql = original
    assert built == [from_rows], (query, built)
    return json.dumps(
        {"rows": [dict(row) for row in rows], "missing": [dict(row) for row in rows.missing_album_rows]},
        sort_keys=True, default=str,
    )


def _assert_same_answers(fixture, queries=QUERIES):
    different = [
        query for query in queries
        if _search_rows(fixture, query, from_rows=True) != _search_rows(fixture, query, from_rows=False)
    ]
    assert not different, f"the stored rows answer these searches differently from the live tables: {different}"


def test_live_the_stored_rows_answer_each_search_as_the_live_tables_do(library, capsys):
    _assert_same_answers(library)
    # The comparison is worth something only where a search finds something: a file's name finds its album, and
    # the log says how much each search found, from the live tables, so an empty case is seen and not assumed.
    assert "First Record" in _search_rows(library, "quagga", from_rows=False)
    assert "First Record" in _search_rows(library, "quagga", from_rows=True)
    found = {}
    for query in QUERIES:
        answer = json.loads(_search_rows(library, query, from_rows=False))
        found[query] = (len(answer["rows"]), len(answer["missing"]))
    with capsys.disabled():
        print(f"\nrows and missing-album rows each search finds in the small library: {found}")


def test_live_the_performers_a_search_finds_on_an_album_are_the_same_from_the_stored_rows(library):
    """A shared release's title finds its members, an unowned compilation's title only its members and none of its
    track artists, and a track finds that track's artist alone."""
    with isolatedPostgres._connect(library.setup_url) as connection:
        # Two tracks by two artists are a split release to the scan, owned by both; here the album is nobody's.
        assert connection.execute(
            """update library.local_albums set artist_id = null, metadata = metadata || %s::jsonb
               where title = 'Gathering'""",
            (json.dumps({"album_artist": "Various Artists", "is_compilation": True, "split_release": False,
                         "is_split_album": False}),),
        ).rowcount == 1
        assert connection.execute(
            """delete from library.local_album_featured_artists as credits using library.local_albums as albums
               where albums.id = credits.album_id and albums.title = 'Gathering'"""
        ).rowcount >= 1
        for album, artist, kind in (
            ("Second Record", "Beta", "featured_member"),
            ("Gathering", "Amberline", "featured_member"),
            ("Gathering", "Alpha", "featured_track_artist"),
            ("Gathering", "Beta", "featured_track_artist"),
        ):
            assert connection.execute(
                """insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind)
                   select albums.library_id, albums.id, artists.id, %s
                   from library.local_albums as albums
                   join library.local_artists as artists
                     on artists.library_id = albums.library_id and artists.name = %s
                   where albums.title = %s""",
                (kind, artist, album),
            ).rowcount == 1, (album, artist)
    for query, album, expected in (
        ("second record", "Second Record", {"Beta": True}),
        ("gathering", "Gathering", {"Amberline": True, "Alpha": False, "Beta": False}),
        ("beta tune", "Gathering", {"Amberline": False, "Alpha": False, "Beta": True}),
    ):
        from_rows = _search_rows(library, query, from_rows=True)
        assert from_rows == _search_rows(library, query, from_rows=False), query
        [row] = [row for row in json.loads(from_rows)["rows"] if row["album_title"] == album]
        found = {credit["artist_name"]: credit["found_by_search"] for credit in row["album_featured_artists"]}
        assert {name: found.get(name) for name in expected} == expected, (query, found)


def test_live_a_whole_search_answer_is_the_same_from_the_stored_rows(library, monkeypatch):
    from music_app.services import search_index

    repository = library.repository
    for query in QUERIES:
        for params in ({"q": query, "surface": "albums"}, {"q": query, "surface": "albums", "all_artists": "1"}):
            answered = []
            with monkeypatch.context() as watched:
                original = search_index.usable
                watched.setattr(search_index, "usable", lambda connection: answered.append(original(connection)) or answered[-1])
                from_rows = repository.build_search_payload(query_params=params)
            assert answered == [True], (query, answered)
            with monkeypatch.context() as live:
                live.setattr(search_index, "usable", lambda _connection: False)
                expected = repository.build_search_payload(query_params=params)
            assert json.dumps(from_rows, sort_keys=True, default=str) == json.dumps(expected, sort_keys=True, default=str), (
                query, params,
            )


@pytest.mark.parametrize("change, statement, params", [
    ("a renamed track", "update library.local_tracks set title = 'Quokka Song' where id in (" + _TRACK_OF_FILE + ")",
     ("%01 quagga%",)),
    ("a removed track", "delete from library.local_tracks where id in (" + _TRACK_OF_FILE + ")", ("%02 plain%",)),
    ("a file gone stale",
     _MARK_FILE_STALE, ("true", "%01 other%")),
    ("a stale file back",
     _MARK_FILE_STALE, ("false", "%stalefile%")),
    ("a renamed album", "update library.local_albums set title = 'Renamed Record' where title = 'Second Record'", ()),
    ("a removed root",
     "update library.library_roots set is_active = false where id in (select library_root_id from library.local_track_files)",
     ()),
])
def test_live_a_change_is_in_the_stored_rows_before_the_next_search_reads_them(library, change, statement, params):
    from music_app.services import search_index

    with isolatedPostgres._connect(library.setup_url) as connection:
        assert connection.execute(statement, params).rowcount >= 1, change
        marks = connection.execute("select count(*) as marks from library.search_index_dirty_albums").fetchone()["marks"]
    assert marks >= 1, f"{change} marks its album"
    # A marked album keeps the live statement answering, inside the search's own snapshot.
    with isolatedPostgres._connect(library.runtime_url) as connection:
        assert search_index.usable(connection) is False
    # The next search evaluates the few marked albums before it takes its snapshot.
    assert search_index.refresh(library.repository) is True
    with isolatedPostgres._connect(library.runtime_url) as connection:
        assert search_index.usable(connection) is True, f"{change}: the marks are evaluated"
    _assert_same_answers(library, [*QUERIES, "quokka", "renamed record", "other"])


def _assert_an_album_change_makes_all_three_marks(connection):
    body = connection.execute(
        "select pg_get_functiondef('library.mark_relation_album_dirty(bigint, bigint, text)'::regprocedure) as body"
    ).fetchone()["body"]
    assert "library.mark_problematic_album_dirty(" in body, "the journal no longer marks Problematic Files"
    assert "library.local_relation_dirty_albums" in body, "the journal no longer marks the gallery"
    assert connection.execute(
        """select count(*) as triggers from pg_trigger
           where tgrelid = 'library.problematic_index_dirty_albums'::regclass and not tgisinternal
             and tgname = 'problematic_index_dirty_albums_search_dirty' and tgenabled <> 'D'"""
    ).fetchone()["triggers"] == 1, "the search mark no longer follows the Problematic Files mark"
    for table in ("local_relation_dirty_albums", "problematic_index_dirty_albums", "search_index_dirty_albums"):
        connection.execute(f"delete from library.{table}")
    album_id = connection.execute(
        "update library.local_tracks set title = 'Quokka Song' where id in (" + _TRACK_OF_FILE + ") returning album_id",
        ("%01 quagga%",),
    ).fetchone()["album_id"]
    marked = {
        table: connection.execute(
            f"select count(*) as marks from library.{table} where album_id = %s", (album_id,),
        ).fetchone()["marks"]
        for table in ("local_relation_dirty_albums", "problematic_index_dirty_albums", "search_index_dirty_albums")
    }
    assert marked == {
        "local_relation_dirty_albums": 1, "problematic_index_dirty_albums": 1, "search_index_dirty_albums": 1,
    }, marked


def test_live_an_album_change_makes_the_gallery_the_problematic_files_and_the_search_mark(library):
    """Three lists follow one journal function, and later migrations replace it: none may drop another's mark.
    The search mark follows the Problematic Files mark, so the function must keep making that one."""
    with isolatedPostgres._connect(library.setup_url) as connection:
        _assert_an_album_change_makes_all_three_marks(connection)


@pytest.mark.parametrize("gone", ["the search mark's trigger", "the Problematic Files mark in the journal function"])
def test_live_the_three_marks_guard_fails_when_one_mark_is_gone(library, gone):
    """The guard above, shown red: with one mark taken away it fails. Nothing of it is kept."""
    with isolatedPostgres._connect(library.setup_url) as connection:
        try:
            if gone.startswith("the search"):
                connection.execute(
                    "drop trigger problematic_index_dirty_albums_search_dirty on library.problematic_index_dirty_albums"
                )
            else:
                body = connection.execute(
                    "select pg_get_functiondef('library.mark_relation_album_dirty(bigint, bigint, text)'::regprocedure) as body"
                ).fetchone()["body"]
                without, removed = re.subn(r"perform\s+library\.mark_problematic_album_dirty\([^;]*;", "", body, flags=re.I)
                assert removed == 1, body
                connection.execute(without)
            with pytest.raises(AssertionError):
                _assert_an_album_change_makes_all_three_marks(connection)
        finally:
            connection.rollback()
    with isolatedPostgres._connect(library.setup_url) as connection:
        _assert_an_album_change_makes_all_three_marks(connection)
        connection.rollback()


def test_live_one_wrong_stored_row_makes_both_comparisons_fail(library, monkeypatch):
    """The comparisons above, shown red: one stored text that no longer says what the album holds, written past
    the marks, and the stored rows answer differently from the live tables."""
    from music_app.services import search_index

    with isolatedPostgres._connect(library.setup_url) as connection:
        assert connection.execute(
            """update library.search_index_track_texts set track_text = replace(track_text, 'quagga', 'okapi')
               where track_text like '%quagga%'"""
        ).rowcount >= 1
        assert connection.execute("select count(*) as marks from library.search_index_dirty_albums").fetchone()["marks"] == 0
    with pytest.raises(AssertionError, match="quagga"):
        _assert_same_answers(library)
    params = {"q": "quagga", "surface": "albums"}
    from_rows = library.repository.build_search_payload(query_params=params)
    monkeypatch.setattr(search_index, "usable", lambda _connection: False)
    live = library.repository.build_search_payload(query_params=params)
    assert json.dumps(from_rows, sort_keys=True, default=str) != json.dumps(live, sort_keys=True, default=str)


def test_live_a_search_during_the_first_fill_answers_as_today_never_with_fewer_albums(library, monkeypatch):
    """The one-time fill is stopped between two of its batches: some albums have their rows, the others do not yet.
    Every search then still gives the live statement's answer. Read from the half-filled rows it would lose albums."""
    from music_app.services import search_index

    repository = library.repository

    def answer(query):
        payload = repository.build_search_payload(query_params={"q": query, "surface": "albums"})
        return json.dumps(payload, sort_keys=True, default=str)

    with monkeypatch.context() as live:
        live.setattr(search_index, "usable", lambda _connection: False)
        todays = {query: answer(query) for query in QUERIES}
    with isolatedPostgres._connect(library.setup_url) as connection:
        albums = connection.execute("select count(*) as albums from library.local_albums").fetchone()["albums"]
        for table in ("search_index_state", "search_index_track_texts", "search_index_albums"):
            connection.execute(f"delete from library.{table}")
    evaluate = search_index.evaluate
    during = []

    def between_two_batches(connection, library_id, album_ids):
        if not during:
            during.append(None)  # the first batch is written and committed before the searches below
            return evaluate(connection, library_id, album_ids)
        if len(during) == 1:
            with isolatedPostgres._connect(library.setup_url) as reader:
                state = reader.execute("select status, done_albums from library.search_index_state").fetchone()
            during.append({
                "state": dict(state),
                "answers": {query: answer(query) for query in QUERIES},
                "from_rows": len(json.loads(_search_rows(library, "e", from_rows=True))["rows"]),
                "live": len(json.loads(_search_rows(library, "e", from_rows=False))["rows"]),
            })
        return evaluate(connection, library_id, album_ids)

    monkeypatch.setattr(search_index, "BATCH", 2)
    monkeypatch.setattr(search_index, "evaluate", between_two_batches)
    search_index._maintain(repository)
    search_index.wait_for_background_work()  # the searches asked for a pass; it found the lock held or nothing to do

    assert len(during) == 2 and albums > 2, (albums, during)
    middle = during[1]
    assert middle["state"] == {"status": "building", "done_albums": 2}
    assert middle["from_rows"] < middle["live"], "the half-filled rows lose albums, so the comparison can fail"
    different = [query for query in QUERIES if middle["answers"][query] != todays[query]]
    assert not different, f"these searches answered differently while the fill was running: {different}"
    with isolatedPostgres._connect(library.runtime_url) as connection:
        assert search_index.usable(connection), "the fill then completes and the rows answer"
    assert {query: answer(query) for query in QUERIES} == todays


def test_live_a_search_never_waits_for_another_evaluator(library):
    """A scan's or a save's pass holds the evaluation lock: the search leaves its marks and reads the live tables."""
    from music_app.services import search_index

    with isolatedPostgres._connect(library.setup_url) as holder:
        library_id = holder.execute("select id from library.libraries where name = 'Local Library'").fetchone()["id"]
        assert holder.execute(
            "update library.local_tracks set title = 'Quokka Song' where id in (" + _TRACK_OF_FILE + ")", ("%01 quagga%",),
        ).rowcount == 1
        holder.commit()
        holder.execute("select pg_advisory_lock(%s, %s::integer)", (search_index._LOCK_NAMESPACE, library_id))
        started = time.monotonic()
        assert search_index.refresh(library.repository) is True
        assert time.monotonic() - started < 5
        with isolatedPostgres._connect(library.runtime_url) as connection:
            assert search_index.usable(connection) is False
        payload = library.repository.build_search_payload(query_params={"q": "quokka", "surface": "albums"})
        assert "First Record" in json.dumps(payload, default=str), "the live tables answer with the change"
        holder.execute("select pg_advisory_unlock(%s, %s::integer)", (search_index._LOCK_NAMESPACE, library_id))


def _sort_times(node):
    """The time by which each sort of a plan had given its last row, in ms: the sort and all below it."""
    own = [round(node["Actual Total Time"])] if "Sort" in str(node.get("Node Type")) else []
    return own + [time for child in node.get("Plans") or () for time in _sort_times(child)]


_INDEX_TABLE_COLUMNS = {
    "search_index_albums": {
        "library_id": "bigint", "album_id": "bigint", "is_active": "boolean", "is_missing": "boolean",
        "track_count": "integer", "total_duration_seconds": "integer",
    },
    "search_index_track_texts": {
        "library_id": "bigint", "album_id": "bigint", "kind": "text", "artist_id": "bigint", "chunk": "integer",
        "track_text": "text",
    },
}


def _most_rows_in_a_step(plan):
    """The most rows one step of the plan handled over all its runs, with the rows its filters threw away. A join
    that compares two lists pair by pair shows here as their product."""
    node = plan.get("Plan", plan)
    own = round((node["Actual Rows"] + node.get("Rows Removed by Filter", 0) + node.get("Rows Removed by Join Filter", 0))
                * node["Actual Loops"])
    return max([own, *(_most_rows_in_a_step(child) for child in node.get("Plans") or ())])


def _detail_rows_read(plan):
    return {table: _rows_read(plan, table) for table in ("local_tracks", "local_track_files")}


def test_live_a_search_from_the_stored_rows_reads_no_track_and_no_file_at_library_scale(monkeypatch, capsys):
    """163,000 files in about 10,900 albums: a search matching one album and a search matching every album both
    read no track and no file from the stored rows. The live statement's reads are printed beside them."""
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    from music_app.services import library_browse_postgres as browse
    from music_app.services import relation_projection_postgres as relations
    from music_app.services import search_index

    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    try:
        with isolatedPostgres._connect(setup_url) as connection:
            _seed_calibration_library(connection)
            albums = connection.execute("select count(*) as albums from library.local_albums").fetchone()["albums"]
            # As after the first fill in production: no statistics on the index's tables, and autovacuum does not
            # bring any while the test runs. Setting a column's type drops what an earlier test left.
            for table, columns in _INDEX_TABLE_COLUMNS.items():
                connection.execute(f"alter table library.{table} set (autovacuum_enabled = false)")
                for column, kind in columns.items():
                    connection.execute(f"alter table library.{table} alter column {column} type {kind}")
        # As the app makes it: a repository given its own way to connect never answers from the stored rows.
        repository = browse.PostgresLibraryBrowseRepository(
            {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url, search_index.ENABLED_KEY: "1"},
        )
        started = time.monotonic()
        search_index._maintain(repository)
        backfill_seconds = time.monotonic() - started
        with isolatedPostgres._connect(setup_url) as connection:
            state = connection.execute("select status, done_albums from library.search_index_state").fetchone()
            assert state["status"] == "ready" and state["done_albums"] == albums, (state, albums)
            assert connection.execute(
                "select count(*) as known from pg_stats where schemaname = 'library' and tablename = any(%s)",
                (list(_INDEX_TABLE_COLUMNS),),
            ).fetchone()["known"] == 0, "the index's tables have no statistics yet"
            sizes = connection.execute(
                """select (select count(*) from library.search_index_albums) as album_rows,
                          (select count(*) from library.search_index_track_texts) as text_rows,
                          pg_table_size('library.search_index_track_texts') as text_bytes,
                          pg_relation_size('library.search_index_track_texts_utf8_hex_trgm_idx') as index_bytes,
                          (select max(length(track_text)) from library.search_index_track_texts) as widest_text"""
            ).fetchone()
        with capsys.disabled():  # the numbers belong in the run's log also when the test passes
            print(f"\nsearch rows backfill: {albums} albums in {backfill_seconds:.1f} s; {dict(sizes)}")

        app_ms = {}
        executed_statement = {}

        def run(query, from_rows, *, keyed_joins_only=False):
            executed = []

            class Recording:
                def __init__(self, connection):
                    self._connection = connection

                def execute(self, sql, params=None):
                    executed.append((sql, params))
                    return self._connection.execute(sql, params)

                def __getattr__(self, name):
                    return getattr(self._connection, name)

            with isolatedPostgres._connect(runtime_url) as connection, search_index.answering(from_rows):
                if keyed_joins_only:
                    # The planner may then only go through one side row by row: every join that has no key to look
                    # the other side up by compares pairs, whatever the statistics say.
                    connection.execute("set enable_hashjoin = off")
                    connection.execute("set enable_mergejoin = off")
                # As the app runs it: the statement and the fetch of its rows, with no EXPLAIN around it.
                started = time.perf_counter()
                rows = repository._load_search_rows(
                    query, browse._root_sidebar_view_state({}), connection=Recording(connection),
                )
                app_ms[(query, from_rows)] = round((time.perf_counter() - started) * 1000)
                sql, params = executed[-1]
                plan = connection.execute("explain (analyze, format json) " + sql, params).fetchone()["QUERY PLAN"][0]
            if from_rows:
                executed_statement[query] = (sql, params, plan)
            answer = json.dumps([dict(row) for row in rows], sort_keys=True, default=str)
            return answer, len(rows), plan

        def check_steps(query, plan, statistics_state):
            most = _most_rows_in_a_step(plan)
            with capsys.disabled():
                print(f"search {query!r}, index tables {statistics_state}: {plan['Execution Time']:.0f} ms, "
                      f"most rows in a step {most}, at most {10 * albums}")
            if most > 10 * albums:
                grown.append(f"{query!r}, index tables {statistics_state}: {most} rows in a step\n"
                             + "\n".join(map(str, _nodes(plan))))

        # One album, a few hundred, every album by its tracks and by its title, one letter with matches, one without.
        queries = ("song 123456", NAMED_ARTIST.lower(), "song", "album", "s", "q")
        grown = []
        never_analysed = {}
        for query in queries:
            never_analysed[query], _, plan = run(query, True)
            check_steps(query, plan, "never analysed")
        with isolatedPostgres._connect(setup_url) as connection:
            for table in _INDEX_TABLE_COLUMNS:
                connection.execute(f"analyze library.{table}")
        for query in queries:
            keyed_answer, _, keyed_plan = run(query, True, keyed_joins_only=True)
            check_steps(query, keyed_plan, "analysed, joins by key only")
            assert keyed_answer == never_analysed[query], f"{query!r}: another plan, another answer"
            answer, matched, plan = run(query, True)
            check_steps(query, plan, "analysed")
            assert answer == never_analysed[query], f"{query!r}: another plan, another answer"
            live_answer, live_matched, live_plan = run(query, False)
            read = _detail_rows_read(plan)
            with capsys.disabled():
                print(
                    f"search {query!r}: {matched} rows; as the app runs it: stored rows {app_ms[(query, True)]} ms, "
                    f"live tables {app_ms[(query, False)]} ms; under EXPLAIN ANALYZE: stored rows "
                    f"{plan['Execution Time']:.0f} ms reading {read}; "
                    f"live tables {live_plan['Execution Time']:.0f} ms reading {_detail_rows_read(live_plan)}"
                )
            assert answer == live_answer, f"{query!r}: {matched} rows from the stored rows, {live_matched} live"
            assert read == {"local_tracks": 0, "local_track_files": 0}, (
                f"{query!r} read tracks or files:\n" + "\n".join(map(str, _nodes(plan)))
            )
            if query == "song":
                every_album = executed_statement[query]

        assert not grown, "steps whose rows grow faster than the albums:\n" + "\n\n".join(grown)

        def median_ms(samples):
            return round(statistics.median(samples) * 1000, 1)

        # A save's part in the database with and without the search mark: one album's tracks renamed in one
        # transaction, each album once, the two arms taking turns.
        with isolatedPostgres._connect(setup_url) as owner:
            chosen = [
                row["id"] for row in owner.execute(
                    "select id from library.local_albums order by id limit 60"
                ).fetchall()
            ]
            timings = {True: [], False: []}
            for position, album_id in enumerate(chosen):
                with_mark = position % 2 == 0
                owner.execute(
                    "alter table library.problematic_index_dirty_albums "
                    + ("enable" if with_mark else "disable")
                    + " trigger problematic_index_dirty_albums_search_dirty"
                )
                owner.commit()
                with isolatedPostgres._connect(runtime_url) as connection:
                    started = time.perf_counter()
                    changed = connection.execute(
                        "update library.local_tracks set title = title || ' again' where album_id = %s", (album_id,),
                    ).rowcount
                    connection.commit()
                    timings[with_mark].append(time.perf_counter() - started)
                assert changed > 0
            owner.execute(
                "alter table library.problematic_index_dirty_albums enable trigger problematic_index_dirty_albums_search_dirty"
            )
            owner.commit()
            marks = owner.execute("select count(*) as marks from library.search_index_dirty_albums").fetchone()["marks"]
            assert marks == len(timings[True]), "the mark is made exactly in the saves that had the trigger"
            with capsys.disabled():
                print(
                    f"one album's tracks renamed, {len(timings[True])} saves each: median {median_ms(timings[True])} ms "
                    f"with the search mark, {median_ms(timings[False])} ms without; slowest {round(max(timings[True]) * 1000, 1)} "
                    f"and {round(max(timings[False]) * 1000, 1)} ms"
                )

            # Catching up: every album marked, as after a scan that touched the whole library.
            owner.execute("select library.mark_search_album_dirty(library_id, id) from library.local_albums")
            owner.commit()
        started = time.monotonic()
        search_index._maintain(repository)
        catch_up = time.monotonic() - started
        with isolatedPostgres._connect(setup_url) as connection:
            assert connection.execute(
                "select count(*) as marks from library.search_index_dirty_albums"
            ).fetchone()["marks"] == 0
        with capsys.disabled():
            print(
                f"catching up {albums} marked albums: {catch_up:.1f} s, so about {catch_up / albums * 15000:.1f} s "
                f"for 15,000 at the same rate"
            )

        # Where the time of a search that matches every album goes, from the stored rows.
        sql, params, plan = every_album
        sorts = _sort_times(plan["Plan"])
        with isolatedPostgres._connect(runtime_url) as connection:
            started = time.perf_counter()
            cursor = connection.execute(sql, params)
            at_client = time.perf_counter()
            rows = cursor.fetchall()
            as_rows = time.perf_counter()
        # The whole answer needs the artist relations, which start-up builds; this seed has none until here.
        assert relations.ensure_relation_projection_ready(repository._config, connect=isolatedPostgres._connect).get("ready")
        with isolatedPostgres._connect(runtime_url) as connection:
            assert search_index.usable(connection), "the answer timed below comes from the stored rows"
        statements = []
        original_statement = browse._search_preview_sql
        monkeypatch.setattr(browse, "_search_preview_sql", lambda *args, **options: statements.append(
            options.get("use_search_index")) or original_statement(*args, **options))
        started_answer = time.perf_counter()
        payload = repository.build_search_payload(query_params={"q": "song", "surface": "albums"})
        built = time.perf_counter()
        assert statements == [True], "the whole answer is read once, from the stored rows"
        body = json.dumps(payload, default=str)
        written = time.perf_counter()
        with capsys.disabled():
            print(
                f"every-album search, stored rows: server {plan['Execution Time']:.0f} ms under EXPLAIN ANALYZE "
                f"(sort nodes, each with what is below it: {sorts}); statement until its result is at the client "
                f"{(at_client - started) * 1000:.0f} ms; making {len(rows)} rows of it {(as_rows - at_client) * 1000:.0f} ms; "
                f"the whole answer built {(built - started_answer) * 1000:.0f} ms; written as JSON "
                f"{(written - built) * 1000:.0f} ms, {len(body.encode('utf-8'))} bytes"
            )
    finally:
        with isolatedPostgres._connect(setup_url) as connection:
            for table in _INDEX_TABLE_COLUMNS:
                connection.execute(f"alter table library.{table} reset (autovacuum_enabled)")
        isolatedPostgres.reset_application_tables(setup_url)
