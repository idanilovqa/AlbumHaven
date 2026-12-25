"""0482: a cover task's save never casts a key that is not an album's Spotify search key.

0266 matched `<album id>:search_spotify` and cast its first part in one OR. Once PL/pgSQL kept a
generic plan for that query, the cast could run as an index condition before the match, so a
normal task (uuid hex id) failed its save, and on a small library the plan read every album on
each save. Possible, never observed in use."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg.rows import dict_row

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations" / "postgres"
_PREVIOUS = MIGRATIONS / "0266_mark_problematic_albums_named_by_rule_keys.sql"
_CURRENT = MIGRATIONS / "0482_read_cover_task_album_after_its_key_matches.sql"


class _OneSession:
    """Hands every writer the same backend, as a pooled lease does across saves."""

    def __init__(self, connection):
        self.connection = connection

    def __call__(self, _url):
        return self

    def __enter__(self):
        return self.connection

    def __exit__(self, *_exc):
        return False


@pytest.fixture
def library(monkeypatch):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)

    def seed(albums):
        with isolatedPostgres._connect(setup_url) as connection:
            library_id = connection.execute("""
                select libraries.id from app.bootstrap_owners owners
                join library.libraries libraries on libraries.owner_account_id = owners.account_id
                where owners.owner_key = 'local-bootstrap-owner' and libraries.name = 'Local Library'
                  and libraries.library_kind = 'local'""").fetchone()["id"]
            artist_id = connection.execute("""
                insert into library.local_artists (library_id, artist_key, name, metadata)
                values (%s, 'cover-task-artist', 'Cover Task Artist', '{}'::jsonb) returning id""",
                                           (library_id,)).fetchone()["id"]
            ids = [row["id"] for row in connection.execute("""
                insert into library.local_albums (library_id, artist_id, album_key, title, metadata)
                select %s, %s, 'cover-task-album-' || n, 'Album ' || n, '{}'::jsonb
                from generate_series(1, %s) n returning id""", (library_id, artist_id, albums)).fetchall()]
            connection.execute("analyze library.local_albums")
            connection.execute("delete from library.problematic_index_dirty_albums")
            connection.commit()
        return library_id, sorted(ids)

    try:
        yield setup_url, runtime_url, seed
    finally:
        isolatedPostgres.reset_application_tables(setup_url)


def _session(runtime_url, plan_cache_mode):
    connection = psycopg.connect(runtime_url, autocommit=True, row_factory=dict_row)
    connection.execute(f"set plan_cache_mode = {plan_cache_mode}")
    return connection


def _marked(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        rows = connection.execute("select album_id from library.problematic_index_dirty_albums").fetchall()
        connection.execute("delete from library.problematic_index_dirty_albums")
        connection.commit()
    return sorted(row["album_id"] for row in rows)


@pytest.mark.parametrize("plan_cache_mode", ["auto", "force_generic_plan"])
def test_live_normal_task_save_after_spotify_saves_on_one_session(library, plan_cache_mode):
    """Spotify outcome saves, then a normal task's save, on one backend through the app's own writers."""
    from music_app.services.cover_lookup_tasks_postgres import CoverLookupTasksPostgresAdapter
    from music_app.services.cover_provider_outcomes_postgres import persist_cover_provider_outcomes

    setup_url, runtime_url, seed = library
    _library_id, album_ids = seed(1000)
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}
    with _session(runtime_url, plan_cache_mode) as connection:
        session = _OneSession(connection)
        for save in range(8):
            persist_cover_provider_outcomes(config, album_id=album_ids[0], album_key="cover-task-album-1",
                                            outcomes={"search_spotify": {"category": "no_candidate",
                                                                         "http_status": 200 + save}},
                                            connect=session)
        assert _marked(setup_url) == [album_ids[0]]
        task_id = uuid.uuid4().hex
        CoverLookupTasksPostgresAdapter(config, connect=session).upsert_notifications(
            [({"id": task_id, "status": "running", "source_family": "cover_lookup"}, None)])
        assert connection.execute("select count(*) as n from ops.cover_lookup_tasks where task_key = %s",
                                  (task_id,)).fetchone()["n"] == 1
    assert _marked(setup_url) == [], "a normal task names no album"


@pytest.mark.parametrize("plan_cache_mode", ["auto", "force_generic_plan", "force_custom_plan"])
def test_live_normal_task_save_reads_no_album(library, plan_cache_mode):
    """The route-scan case: at a 20-album library a normal task's changing save reads no album row."""
    setup_url, runtime_url, seed = library
    library_id, _album_ids = seed(20)
    task_key = uuid.uuid4().hex
    reads = []
    with _session(runtime_url, plan_cache_mode) as connection:
        connection.execute("insert into ops.cover_lookup_tasks (library_id, task_key, status, metadata) "
                           "values (%s, %s, 'pending', '{}'::jsonb)", (library_id, task_key))
        counters = """select coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) as rows
                      from pg_stat_xact_user_tables where schemaname = 'library' and relname = 'local_albums'"""
        for save in range(8):
            with connection.transaction():
                before = connection.execute(counters).fetchone()["rows"]
                connection.execute("update ops.cover_lookup_tasks set metadata = %s::jsonb where task_key = %s",
                                   (json.dumps({"save": save}), task_key))
                reads.append(connection.execute(counters).fetchone()["rows"] - before)
    assert reads == [0] * 8, f"album rows read per save: {reads}"


_STEPS = (
    ("insert Spotify", "insert into ops.cover_lookup_tasks (library_id, task_key, status, metadata) "
                       "values (%(library)s, %(first)s || ':search_spotify', 'pending', '{}'::jsonb)"),
    ("update Spotify", "update ops.cover_lookup_tasks set status = 'completed' "
                       "where task_key = %(first)s || ':search_spotify'"),
    ("unchanged update", "update ops.cover_lookup_tasks set status = 'completed' "
                         "where task_key = %(first)s || ':search_spotify'"),
    ("Spotify to Spotify", "update ops.cover_lookup_tasks set task_key = %(second)s || ':search_spotify' "
                           "where task_key = %(first)s || ':search_spotify'"),
    ("Spotify to normal", "update ops.cover_lookup_tasks set task_key = %(normal)s "
                          "where task_key = %(second)s || ':search_spotify'"),
    ("update normal", "update ops.cover_lookup_tasks set metadata = '{\"a\": 1}'::jsonb where task_key = %(normal)s"),
    ("normal to Spotify", "update ops.cover_lookup_tasks set task_key = %(first)s || ':search_spotify' "
                          "where task_key = %(normal)s"),
    ("insert normal", "insert into ops.cover_lookup_tasks (library_id, task_key, status, metadata) "
                      "values (%(library)s, %(other)s, 'pending', '{}'::jsonb)"),
    ("insert absent album", "insert into ops.cover_lookup_tasks (library_id, task_key, status, metadata) "
                            "values (%(library)s, '999999999:search_spotify', 'pending', '{}'::jsonb)"),
    ("delete Spotify", "delete from ops.cover_lookup_tasks where task_key = %(first)s || ':search_spotify'"),
    ("delete normal", "delete from ops.cover_lookup_tasks where task_key = %(other)s"),
)


def _marks_per_step(setup_url, runtime_url, library_id, album_ids, function_sql):
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(function_sql)
        connection.execute("delete from ops.cover_lookup_tasks")
        connection.execute("delete from library.problematic_index_dirty_albums")
        connection.commit()
    values = {"library": library_id, "first": str(album_ids[0]), "second": str(album_ids[1]),
              "normal": uuid.uuid4().hex, "other": uuid.uuid4().hex}
    marks = []
    with _session(runtime_url, "auto") as connection:
        for name, statement in _STEPS:
            connection.execute(statement, values)
            marks.append((name, _marked(setup_url)))
    return marks


def test_live_cover_task_marks_are_the_previous_functions(library):
    """Every insert, update and delete marks the albums 0266 marked, both albums of a Spotify key change included."""
    setup_url, runtime_url, seed = library
    library_id, album_ids = seed(20)
    previous = _PREVIOUS.read_text(encoding="utf-8")
    current = _CURRENT.read_text(encoding="utf-8")
    try:
        expected = _marks_per_step(setup_url, runtime_url, library_id, album_ids, previous)
    finally:
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute(current)
            connection.commit()
    assert dict(expected)["Spotify to Spotify"] == sorted(album_ids[:2])
    assert _marks_per_step(setup_url, runtime_url, library_id, album_ids, current) == expected


@pytest.mark.parametrize("plan_cache_mode", ["auto", "force_generic_plan"])
def test_live_spotify_key_past_bigint_saves_and_marks_nothing(library, plan_cache_mode):
    """A key whose number no bigint holds names no album: its insert, update and delete still save."""
    setup_url, runtime_url, seed = library
    library_id, _album_ids = seed(20)
    key = "99999999999999999999:search_spotify"
    with _session(runtime_url, plan_cache_mode) as connection:
        connection.execute("insert into ops.cover_lookup_tasks (library_id, task_key, status, metadata) "
                           "values (%s, %s, 'pending', '{}'::jsonb)", (library_id, key))
        connection.execute("update ops.cover_lookup_tasks set status = 'completed' where task_key = %s", (key,))
        connection.execute("delete from ops.cover_lookup_tasks where task_key = %s", (key,))
    assert _marked(setup_url) == []
