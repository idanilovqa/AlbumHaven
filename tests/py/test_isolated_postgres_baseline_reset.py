"""The shared migrated baseline: a test that resets after another test's writes starts exactly where a schema drop
and full migration replay would have left it, and anything emptying rows cannot restore forces that replay."""
from __future__ import annotations

import pytest
from psycopg import sql

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401


def _owned_state(setup_url: str) -> dict[str, object]:
    """Every owned table's rows and planner statistics, every application sequence's position and every table's size
    on disk (dead rows a later scan reads count too), as one comparable value. Times and the seeding transaction's
    id differ between any two seeds, so they are left out."""
    with isolatedPostgres._connect(setup_url) as connection:
        tables = connection.execute(
            "select schemaname, tablename from pg_catalog.pg_tables where schemaname = any(%s) order by 1, 2",
            (list(isolatedPostgres._APPLICATION_SCHEMAS),),
        ).fetchall()
        rows = {}
        for table in isolatedPostgres._reset_owned_table_rows(tables):
            name = (table["schemaname"], table["tablename"])
            rows[".".join(name)] = connection.execute(
                sql.SQL(
                    "select coalesce(jsonb_agg(to_jsonb(t) - 'created_at' - 'updated_at' - 'last_invalidation_xid'"
                    " order by to_jsonb(t)::text),"
                    " '[]'::jsonb) as rows from {} t"
                ).format(sql.Identifier(*name))
            ).fetchone()["rows"]
        sequences = {
            row["name"]: row["last_value"]
            for row in connection.execute(
                "select schemaname || '.' || sequencename as name, last_value from pg_catalog.pg_sequences"
                " where schemaname = any(%s)",
                (list(isolatedPostgres._APPLICATION_SCHEMAS),),
            ).fetchall()
        }
        sizes = {
            f"{row['schemaname']}.{row['relname']}": row["size"]
            for row in connection.execute(
                "select n.nspname as schemaname, c.relname, pg_catalog.pg_total_relation_size(c.oid) as size"
                " from pg_catalog.pg_class c join pg_catalog.pg_namespace n on n.oid = c.relnamespace"
                " where c.relkind = 'r' and n.nspname = any(%s)",
                (list(isolatedPostgres._APPLICATION_SCHEMAS),),
            ).fetchall()
        }
        statistics = {
            ".".join(table): row["statistics"] for table, row in isolatedPostgres._owned_tables(connection).items()
        }
    return {"rows": rows, "sequences": sequences, "sizes": sizes, "statistics": statistics}


@pytest.fixture
def replayed_baseline(watcher_repair_inventory):  # noqa: F811
    """The state a full replay leaves, taken right after one; the inventory's roots are saved again after it."""
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore

    fixture = watcher_repair_inventory
    isolatedPostgres.drop_application_schemas(fixture.setup_url)
    isolatedPostgres.reset_to_prepared_baseline(fixture.setup_url, fixture.runtime_url)
    replayed = _owned_state(fixture.setup_url)
    PostgresLibraryRootSettingsStore(fixture.config).save_settings({
        "main_library_roots": [fixture.roots[0]], "hoarding_library_roots": [fixture.roots[1]],
        "new_arrivals_roots": [],
    })
    return fixture, replayed


def _refuse_replay(monkeypatch):
    def replay(_setup_url):
        raise AssertionError("The reset replayed the migrations although the baseline was intact.")

    monkeypatch.setattr(isolatedPostgres, "drop_application_schemas", replay)


def _count_replays(monkeypatch) -> list[str]:
    replays: list[str] = []
    original = isolatedPostgres.drop_application_schemas

    def replay(setup_url):
        replays.append(setup_url)
        original(setup_url)

    monkeypatch.setattr(isolatedPostgres, "drop_application_schemas", replay)
    return replays


def test_a_reset_after_real_writes_leaves_no_row_of_the_previous_test(replayed_baseline, monkeypatch):
    fixture, replayed = replayed_baseline
    fixture.seed(
        fixture.entry("Owner/Left Behind/01.flac", album="Left Behind"),
        fixture.entry("Owner/Left Behind/02.flac", album="Left Behind"),
        fixture.entry("Owner/Hoarded/01.flac", root=1, album="Hoarded"),
    )
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("select nextval('library.cover_save_order')")
    written = _owned_state(fixture.setup_url)
    assert written["rows"]["library.local_albums"], "the seed wrote albums for the reset to remove"
    assert written != replayed

    _refuse_replay(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(fixture.setup_url, fixture.runtime_url)

    assert _owned_state(fixture.setup_url) == replayed
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        counters = connection.execute(
            """
            select c.relname,
                   pg_catalog.pg_stat_get_mod_since_analyze(c.oid) + pg_catalog.pg_stat_get_dead_tuples(c.oid)
                     + pg_catalog.pg_stat_get_ins_since_vacuum(c.oid) as autovacuum_counters
            from pg_catalog.pg_class c join pg_catalog.pg_namespace n on n.oid = c.relnamespace
            where n.nspname = 'library' and c.relname in ('local_albums', 'local_tracks', 'local_track_files')
            """
        ).fetchall()
    assert {row["relname"]: row["autovacuum_counters"] for row in counters} == dict.fromkeys(
        ("local_albums", "local_tracks", "local_track_files"), 0
    ), "autovacuum's counters start over, as after a replay"


def test_an_analyze_of_the_server_while_the_tables_are_emptied_replays_the_migrations(replayed_baseline, monkeypatch):
    """An autovacuum worker the last test's changes called can analyze a table between the comparison of its
    statistics and the reset of its counters: the next test then began with tables that were analyzed empty."""
    fixture, replayed = replayed_baseline
    reset_previews = isolatedPostgres._reset_generated_preview_storage

    def analyzed_meanwhile(connection):
        reset_previews(connection)
        connection.commit()
        with isolatedPostgres._connect(fixture.setup_url) as worker:
            worker.execute("analyze library.local_albums")

    replays = _count_replays(monkeypatch)
    with monkeypatch.context() as patched:
        patched.setattr(isolatedPostgres, "_reset_generated_preview_storage", analyzed_meanwhile)
        isolatedPostgres.reset_to_prepared_baseline(fixture.setup_url, fixture.runtime_url)

    assert replays == [fixture.setup_url]
    assert _owned_state(fixture.setup_url) == replayed


def test_an_analyze_of_the_server_before_a_table_is_truncated_replays_the_migrations(replayed_baseline, monkeypatch):
    """The same worker a moment earlier, on the last test's rows: the truncate takes the row count back, so the table
    looks never analyzed, but its column statistics stay and the next test's statements are planned by them."""
    fixture, replayed = replayed_baseline
    fixture.seed(fixture.entry("Owner/Left Behind/01.flac", album="Left Behind"))
    read_tables = isolatedPostgres._owned_tables
    analyzed = []

    def analyzed_after_the_comparison(connection):
        tables = read_tables(connection)
        if not analyzed:
            with isolatedPostgres._connect(fixture.setup_url) as worker:
                worker.execute("analyze library.local_albums")
                analyzed.append(worker.execute(
                    "select count(*) as n from pg_catalog.pg_stats"
                    " where schemaname = 'library' and tablename = 'local_albums'").fetchone()["n"])
        return tables

    replays = _count_replays(monkeypatch)
    with monkeypatch.context() as patched:
        patched.setattr(isolatedPostgres, "_owned_tables", analyzed_after_the_comparison)
        isolatedPostgres.reset_to_prepared_baseline(fixture.setup_url, fixture.runtime_url)

    assert analyzed[0] > 0, "the analyze stored column statistics for the reset to notice"
    assert replays == [fixture.setup_url]
    assert _owned_state(fixture.setup_url) == replayed


@pytest.mark.parametrize(
    "change",
    [
        "revoke select on library.local_albums from album_haven_app",
        "create table app.left_behind_by_a_test (id bigint primary key)",
        "alter table library.local_albums add column left_behind text",
        "create index left_behind_idx on library.local_albums (id)",
        "create or replace function library.left_behind() returns int language sql as 'select 1'",
        "update app.client_surface_classes set description = description || ' (changed by a test)'",
        "analyze library.local_albums",
    ],
    ids=["privilege", "table", "column", "index", "function", "migration-owned-row", "planner-statistics"],
)
def test_a_change_a_reset_cannot_restore_replays_the_migrations(replayed_baseline, monkeypatch, change):
    fixture, replayed = replayed_baseline
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(change)

    replays = _count_replays(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(fixture.setup_url, fixture.runtime_url)

    assert replays == [fixture.setup_url]
    assert _owned_state(fixture.setup_url) == replayed
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        leftovers = connection.execute(
            """
            select
              to_regclass('app.left_behind_by_a_test') is null as no_table,
              to_regclass('library.left_behind_idx') is null as no_index,
              to_regprocedure('library.left_behind()') is null as no_function,
              not exists (select 1 from information_schema.columns
                          where table_schema = 'library' and table_name = 'local_albums'
                            and column_name = 'left_behind') as no_column
            """
        ).fetchone()
    assert all(leftovers.values()), leftovers
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert connection.execute(
            "select has_table_privilege('library.local_albums', 'SELECT') as granted"
        ).fetchone()["granted"]


def test_a_harmless_catalog_rewrite_keeps_the_baseline_without_a_replay(replayed_baseline, monkeypatch):
    """A truncation gives its table a new file and catalog row version, which the cheap check sees; the full
    fingerprint then confirms nothing that matters changed."""
    fixture, replayed = replayed_baseline
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("truncate table library.local_albums restart identity cascade")

    _refuse_replay(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(fixture.setup_url, fixture.runtime_url)
    isolatedPostgres.reset_to_prepared_baseline(fixture.setup_url, fixture.runtime_url)

    assert _owned_state(fixture.setup_url) == replayed
