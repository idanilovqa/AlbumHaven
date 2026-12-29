"""Case 55 (0294): a loose change re-checks only its group, never every loose track.

A loose file has no artist tag ("Missing artist"); its group is (root, physical parent folder).
"""
from __future__ import annotations

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _finish_live_reconciliation, watcher_repair_inventory,
)
from tests.py.test_problematic_albums import (
    _as_served, _evaluated_problematic_items, _indexed_problematic_items, _ready_problematic_index, _watcher_pass,
)


@pytest.fixture
def loose_library(watcher_repair_inventory, monkeypatch):
    from music_app.services import problematic_index

    fixture = watcher_repair_inventory

    def stray(folder, *, root=0, title="01"):
        entry = fixture.entry(f"Owner/{folder}/{title}.flac", root=root, artist="")
        entry["album_artist"] = ""
        return entry

    fixture.stray = stray
    fixture.strays = {"A": stray("Strays A"), "B": stray("Strays B"), "Hoard": stray("Strays H", root=1)}
    fixture.seed(*(fixture.entry(f"Owner/Album/{track}.flac") for track in ("01", "02", "03")),
                 *fixture.strays.values())
    fixture.database_url = fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"]
    # The first backfill runs in the background, so it may run before this; afterwards marks stay where a test
    # can read them: nothing drains in the background.
    _ready_problematic_index(fixture.database_url)
    problematic_index.wait_for_background_work()
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda _repository: None)
    return fixture


def _rows(fixture, sql, params=()):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        cursor = connection.execute(sql, params)
        return cursor.fetchall() if cursor.description is not None else []


def _marked_groups(fixture):
    """Marked groups by folder name, casefolded: the stored folder is the path key's (lower case)."""
    return {row["folder"].rsplit("/", 1)[-1].casefold() for row in _rows(
        fixture, "select folder from library.problematic_loose_groups where marked_xid is not null")}


def _named(*names):
    return {name.casefold() for name in names}


def _loose_items(fixture):
    from music_app.services import library_browse_postgres as browse

    return {item["key"]: item for item in _indexed_problematic_items(fixture.database_url, limit=50)
            if browse._is_problematic_loose_tracks_key(item["key"])}


def test_live_a_loose_edit_marks_its_group_only_and_a_read_matches_a_full_rebuild(loose_library):
    fixture = loose_library
    assert len(_loose_items(fixture)) == 3
    assert _marked_groups(fixture) == set()

    edited = {**fixture.strays["A"], "title": "Renamed stray"}
    _watcher_pass(fixture, active=[edited])

    assert _marked_groups(fixture) == _named("Strays A"), "A loose edit marks exactly its own group."
    assert _rows(fixture, "select count(*) as n from library.problematic_index_dirty_albums where album_id <= 0")[0]["n"] == 0
    assert _as_served(_indexed_problematic_items(fixture.database_url, limit=50)) == _as_served(
        _evaluated_problematic_items(fixture.config))
    assert _marked_groups(fixture) == set(), "The read drained the group's mark."


def test_live_a_group_whose_last_loose_file_joins_an_album_loses_its_item_and_keeps_its_row(loose_library):
    fixture = loose_library
    before = _loose_items(fixture)
    rows_before = _rows(fixture, "select count(*) as n from library.problematic_loose_groups")[0]["n"]

    # An album of its own: tagged as the three-track album elsewhere, it would be a redundant subset copy,
    # which the scan keeps loose.
    tagged = {**fixture.strays["B"], "artist": "Owner", "album_artist": "Owner", "album": "Strays B Album"}
    _watcher_pass(fixture, active=[tagged])
    _finish_live_reconciliation(fixture.config)  # the new album's relations publish, as production queues them

    after = _loose_items(fixture)
    assert len(after) == len(before) - 1, "The group with no loose file left keeps no item."
    assert _rows(fixture, "select count(*) as n from library.problematic_loose_groups")[0]["n"] == rows_before
    assert _marked_groups(fixture) == set()
    assert _as_served(_indexed_problematic_items(fixture.database_url, limit=50)) == _as_served(
        _evaluated_problematic_items(fixture.config))


def test_live_deactivating_a_root_hides_its_groups_and_writes_nothing(loose_library):
    fixture = loose_library
    visible = _loose_items(fixture)
    stored = _rows(fixture, "select item_key, root_id, item from library.problematic_index_items order by item_key")

    _rows(fixture, "update library.library_roots set is_active = false where root_path = %s",
          (fixture.roots[1]["path"],))

    hidden = _loose_items(fixture)
    assert len(hidden) == len(visible) - 1, "The inactive root's group is not served."
    assert _rows(fixture, "select item_key, root_id, item from library.problematic_index_items order by item_key") == stored
    assert _marked_groups(fixture) == set(), "A root change marks no group."

    _rows(fixture, "update library.library_roots set is_active = true where root_path = %s",
          (fixture.roots[1]["path"],))
    assert _loose_items(fixture) == visible


def test_live_readiness_counts_waiting_loose_groups(loose_library):
    from music_app.services import library_browse_postgres as browse, problematic_index

    fixture = loose_library
    repository = browse.PostgresLibraryBrowseRepository({**fixture.config, problematic_index.ENABLED_KEY: "1"})
    _watcher_pass(fixture, active=[{**fixture.strays["A"], "title": "Waiting"}])

    assert problematic_index.serving_readiness(repository)["changed_loose_groups_waiting"] == 1
    problematic_index.prepare_for_serving(repository)
    assert problematic_index.serving_readiness(repository)["changed_loose_groups_waiting"] == 0


def _rows_read_for_a_page(fixture, limit):
    """Rows every scan of the items table returned for one page, from EXPLAIN ANALYZE."""
    import json

    from music_app.services import problematic_index

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        plan = connection.execute(
            "explain (analyze, format json) " + problematic_index._READ_PAGE_SQL,
            # The owner's read, which also lists the MusicBrainz labels: the wider of the two pages.
            {"after": None, "needle": "", "reasons": [], "with_reason_types": False, "musicbrainz_owner": True,
             "limit": limit + 1},
        ).fetchone()
    plan = plan[0] if isinstance(plan, (list, tuple)) else next(iter(plan.values()))
    plan = json.loads(plan) if isinstance(plan, str) else plan
    read = 0

    def walk(node):
        nonlocal read
        if node.get("Relation Name") == "problematic_index_items":
            read += int(node.get("Actual Rows", 0)) * int(node.get("Actual Loops", 1))
        for child in node.get("Plans", []):
            walk(child)

    walk(plan[0]["Plan"])
    return read


def test_live_a_page_reads_a_bounded_number_of_items_past_an_inactive_root(loose_library):
    """6.5's correction c: groups under an inactive root that sort before every item shown are never read,
    so a page reads the same number of rows with 20 or 400 of them."""
    fixture = loose_library
    root_id = _rows(fixture, "select id from library.library_roots where root_path = %s",
                    (fixture.roots[1]["path"],))[0]["id"]
    library_id = _rows(fixture, "select library_id from library.library_roots where id = %s", (root_id,))[0]["library_id"]
    _rows(fixture, "update library.library_roots set is_active = false where id = %s", (root_id,))

    def hide(numbers):
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.cursor().executemany(
                """insert into library.problematic_index_items
                     (library_id, item_key, album_id, root_id, sort_name, sort_artist, sort_year, sort_key,
                      search_text, duplicate_identities, item)
                   values (%s, %s, null, %s, %s, '', '', %s, '', '{}', '{}'::jsonb)""",
                [(library_id, f"loose-source::hidden{number:06}", root_id, f"!{number:06}", f"hidden{number:06}")
                 for number in numbers],
            )

    reads = {}
    hide(range(20))
    reads[20] = _rows_read_for_a_page(fixture, limit=2)
    hide(range(20, 400))
    reads[400] = _rows_read_for_a_page(fixture, limit=2)

    assert reads[20] == reads[400], f"Rows read grew with the hidden items: {reads}."
    assert reads[400] <= 3 * 3, f"A page of 2 read {reads[400]} items."


# 6.5's first condition: a key mismatch would leave marks that never clear an item.
KEY_PATHS = [
    pytest.param(r"C:\Music\Artist\Album\01 - Song.flac", id="windows-backslashes"),
    pytest.param(r"c:\MUSIC\artist\ALBUM\01 - Song.flac", id="windows-mixed-case"),
    pytest.param("D:/Music/Artist/Album/01.flac", id="windows-forward-slashes"),
    pytest.param(r"C:\Music/Mixed\Separators/01.flac", id="windows-mixed-separators"),
    pytest.param("C:\\Music\\Artist\\Album\\", id="windows-trailing-separator"),
    pytest.param(r"C:\01.flac", id="windows-drive-root"),
    pytest.param("/music/artist/album/01.flac", id="posix"),
    pytest.param("/Music/Artist/Album/", id="posix-trailing-separator"),
    pytest.param("/01.flac", id="posix-root"),
    pytest.param("/music/Caf\u00e9/01.flac", id="non-ascii-nfc"),
    pytest.param("/music/Cafe\u0301/01.flac", id="non-ascii-nfd"),
    pytest.param(r"C:\Музыка\Тестовый артист\Альбом\01.flac", id="cyrillic"),
    pytest.param("/music/試験アーティスト/Test Album/01.flac", id="cjk"),
]


@pytest.mark.parametrize("path", KEY_PATHS)
def test_live_the_sql_group_key_equals_the_loaders_for_every_path_shape(watcher_repair_inventory, path):
    """The group a trigger marks (0294's key over the stored scan_physical_parent) is the group the loader
    builds an item for (_problematic_loose_group_key over its identity), for every path shape."""
    from music_app.services import library_browse_postgres as browse
    from music_app.services.library_inventory_postgres import _membership_problem_group_identity_sql

    fixture = watcher_repair_inventory
    root_id = 7
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        # The stored column's own expression, read from the catalog, never retyped here.
        generated = connection.execute(
            """select pg_get_expr(defaults.adbin, defaults.adrelid) as expression
               from pg_attrdef defaults
               join pg_attribute columns on columns.attrelid = defaults.adrelid and columns.attnum = defaults.adnum
               where defaults.adrelid = 'library.local_track_files'::regclass
                 and columns.attname = 'scan_physical_parent'""",
        ).fetchone()["expression"]
        connection.execute(
            f"""create temp table key_paths (private_path text,
                  scan_physical_parent text generated always as ({generated}) stored)""")
        connection.execute("insert into key_paths (private_path) values (%s)", (path,))
        row = connection.execute(
            f"""select scan_physical_parent as stored_folder,
                  library.problematic_loose_group_key(%(root)s, scan_physical_parent) as sql_key,
                  {_membership_problem_group_identity_sql("%(root)s", "private_path")} as loader_identity,
                  split_part({_membership_problem_group_identity_sql("%(root)s", "private_path")}, chr(1), 2)
                    as loader_folder
                from key_paths""",
            {"root": root_id},
        ).fetchone()

    assert row["loader_folder"] == row["stored_folder"], "The trigger and the loader name different folders."
    assert row["sql_key"] == browse._problematic_loose_group_key(row["loader_identity"]), (
        "The marked group's key is not the item's key.")


def test_live_a_loose_card_names_its_folder_in_the_path_s_own_letter_case(loose_library):
    """Owner (2026-12-11): a Loose Tracks card's folder keeps its capitals, never the folded group key."""
    from pathlib import PureWindowsPath

    fixture = loose_library
    folders = {item["loose_track_folder_path"] for item in _loose_items(fixture).values()}

    assert folders == {PureWindowsPath(stray["path"]).parent.as_posix() for stray in fixture.strays.values()}


DISPLAY_FOLDERS = [
    pytest.param(r"C:\Music\Artist\Album\01 - Song.flac", "C:/Music/Artist/Album", id="windows-backslashes"),
    pytest.param(r"c:\MUSIC\artist\ALBUM\01 - Song.flac", "c:/MUSIC/artist/ALBUM", id="windows-mixed-case"),
    pytest.param("D:/Music/Artist/Album/01.flac", "D:/Music/Artist/Album", id="windows-forward-slashes"),
    pytest.param(r"C:\Music/Mixed\Separators/01.flac", "C:/Music/Mixed/Separators", id="windows-mixed-separators"),
    pytest.param(r"C:\01.flac", "C:", id="windows-drive-root"),
    pytest.param("/Music/Artist/Album/01.flac", "/Music/Artist/Album", id="posix"),
    pytest.param(r"D:\Music\Russian Metal\Экстроверт\01.flac", "D:/Music/Russian Metal/Экстроверт", id="cyrillic"),
]


@pytest.mark.parametrize(("path", "shown"), DISPLAY_FOLDERS)
def test_live_the_shown_loose_folder_keeps_the_path_s_case_and_keys_to_its_group(
    watcher_repair_inventory, path, shown,
):
    """The folder a loose card shows is the file's parent as written; keyed, it is its group's folder."""
    from music_app.services.album_local_membership import physical_album_folder_display_sql, physical_album_folder_sql

    shown_sql = physical_album_folder_display_sql("%(path)s::text")
    with isolatedPostgres._connect(watcher_repair_inventory.setup_url) as connection:
        row = connection.execute(
            f"""select {shown_sql} as shown, {physical_album_folder_sql("%(path)s::text")} as folder,
                  {physical_album_folder_sql(f"({shown_sql} || '/01.flac')")} as shown_folder""",
            {"path": path},
        ).fetchone()

    assert row["shown"] == shown
    assert row["shown_folder"] == row["folder"], "The shown folder keys to another group's folder."


def _library_id(fixture):
    return _rows(fixture, "select id from library.libraries where library_kind = 'local' limit 1")[0]["id"]


def _event_move_between_folders(fixture):
    moved = fixture.stray("Strays C")
    _watcher_pass(fixture, active=[moved], deleted=[fixture.strays["A"]["path"]])
    return {"Strays A", "Strays C"}


def _event_override(fixture):
    _rows(fixture, """insert into library.exception_overrides (library_id, track_key, override_payload)
                      values (%s, %s, '{"exception_type": "Non-album rarity"}'::jsonb)""",
          (_library_id(fixture), fixture.strays["A"]["path"]))
    return {"Strays A"}


def _event_rule_added_then_reverted(fixture):
    from music_app.services import library_browse_postgres as browse

    key = browse._problem_identity_row_key(fixture.strays["B"]["path"], "Missing artist", scope="file")
    _rows(fixture, "insert into library.ignored_repairs (library_id, repair_key) values (%s, %s)",
          (_library_id(fixture), key))
    _assert_read_is_a_full_rebuild(fixture)
    _rows(fixture, "delete from library.ignored_repairs where repair_key = %s", (key,))
    return {"Strays B"}


def _event_root_renamed(fixture):
    _rows(fixture, "update library.library_roots set metadata = metadata || '{\"label\": \"Renamed\"}'::jsonb "
                   "where root_path = %s", (fixture.roots[1]["path"],))
    return set()


def _event_root_deleted(fixture):
    _rows(fixture, "delete from library.library_roots where root_path = %s", (fixture.roots[1]["path"],))
    return {"Strays H"}


def _event_stale_and_back(fixture):
    path = fixture.strays["A"]["path"]
    stale = """update library.local_track_files
               set metadata = jsonb_set(metadata, '{scan_cache,stale}', to_jsonb(%s::boolean))
               where private_path = %s"""
    _rows(fixture, stale, (True, path))  # scan_cache_stale is generated from metadata.scan_cache.stale
    assert _marked_groups(fixture) <= _named("Strays A")
    _assert_read_is_a_full_rebuild(fixture)
    _rows(fixture, stale, (False, path))
    return {"Strays A"}


def _event_artist_renamed(fixture):
    _rows(fixture, "update library.local_artists set name = name || ' (renamed)', sort_name = sort_name || 'z'")
    # Loose files have no artist tag; a group is marked only if one of its tracks names a renamed artist.
    return {row["folder"].rsplit("/", 1)[-1] for row in _rows(fixture, """
        select distinct files.scan_physical_parent as folder from library.local_track_files files
        join library.local_tracks tracks on tracks.id = files.track_id
        where tracks.album_id is null and tracks.artist_id is not null""")}


def _assert_read_is_a_full_rebuild(fixture):
    assert _as_served(_indexed_problematic_items(fixture.database_url, limit=50)) == _as_served(
        _evaluated_problematic_items(fixture.config))


EVENTS = [
    pytest.param(_event_move_between_folders, id="move-between-folders"),
    pytest.param(_event_override, id="override"),
    pytest.param(_event_rule_added_then_reverted, id="rule-added-then-reverted"),
    pytest.param(_event_root_renamed, id="root-renamed"),
    pytest.param(_event_root_deleted, id="root-deleted"),
    pytest.param(_event_stale_and_back, id="stale-and-back"),
    pytest.param(_event_artist_renamed, id="artist-renamed"),
]


@pytest.mark.parametrize("event", EVENTS)
def test_live_each_event_marks_only_its_groups_and_a_read_equals_a_full_rebuild(loose_library, event):
    fixture = loose_library
    _assert_read_is_a_full_rebuild(fixture)
    assert _marked_groups(fixture) == set()

    affected = _named(*event(fixture))

    assert _marked_groups(fixture) <= affected, f"Unaffected groups marked: {_marked_groups(fixture) - affected}."
    _finish_live_reconciliation(fixture.config)  # what production publishes after the event's writes
    _assert_read_is_a_full_rebuild(fixture)
    assert _marked_groups(fixture) == set()


def test_live_0294_applies_over_existing_loose_rows_and_reruns_idempotently(loose_library):
    """6.5's third condition: on a library that already has loose files and items, 0294 builds one group row
    per loose group and gives every loose item its root; running it again changes nothing."""
    from pathlib import Path

    fixture = loose_library
    migration = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
                 / "0294_mark_loose_groups_for_problematic_index.sql").read_text(encoding="utf-8")

    def state():
        return (
            _rows(fixture, "select item_key, root_id, folder, marked_xid is not null as marked "
                           "from library.problematic_loose_groups order by item_key"),
            _rows(fixture, "select item_key, root_id from library.problematic_index_items "
                           "where album_id is null order by item_key"),
            _rows(fixture, """select indexname, indexdef from pg_indexes where schemaname = 'library'
                              and indexname in ('problematic_loose_groups_marked_idx',
                                'problematic_index_items_root_order_idx', 'local_track_files_loose_group_idx')
                              order by indexname"""),
        )

    built = state()
    loose_groups = _rows(fixture, """select count(distinct (library_root_id, scan_physical_parent)) as n
        from library.local_track_files where scan_cache_stale is false
          and nullif(metadata #>> '{scan_cache,file_entry,local_album_membership_problem}', '') is not null""")[0]["n"]
    assert len(built[0]) == loose_groups == 3
    assert all(row["root_id"] is not None for row in built[1])

    # As a library looked before 0294: no group rows, and loose items without a root.
    _rows(fixture, "delete from library.problematic_loose_groups")
    _rows(fixture, "update library.problematic_index_items set root_id = null")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(migration)
    groups, items, indexes = state()
    assert [(row["item_key"], row["root_id"], row["folder"]) for row in groups] == [
        (row["item_key"], row["root_id"], row["folder"]) for row in built[0]]
    assert items == built[1] and indexes == built[2]

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(migration)
    assert state() == (groups, items, indexes), "0294 is not idempotent."


def _table_rows(fixture, drain_connection):
    """Rows read and written per library table so far, after the drain's backend has flushed its stats."""
    import time

    drain_connection.execute("select pg_stat_force_next_flush()")
    drain_connection.execute("select 1")  # idle after this: the forced flush happens
    previous = None
    for _ in range(40):
        with isolatedPostgres._connect(fixture.setup_url) as reader:
            reader.execute("select pg_stat_clear_snapshot()")
            current = {row["relname"]: (int(row["read"]), int(row["written"])) for row in reader.execute(
                """select relname, coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) as read,
                          n_tup_ins + n_tup_upd + n_tup_del as written
                   from pg_stat_user_tables where schemaname = 'library'""").fetchall()}
        if current == previous:
            return current
        previous = current
        time.sleep(0.05)
    return previous


def _one_loose_edit_drain(fixture, title, phase=lambda _name: None):
    """Rows the drain of one loose file's edit read and wrote, per table."""
    import psycopg
    from psycopg.rows import dict_row

    from music_app.services import library_browse_postgres as browse, problematic_index

    repository = browse.PostgresLibraryBrowseRepository({**fixture.config, problematic_index.ENABLED_KEY: "1"})
    # Nothing waits before the edit: the deploy step drains every group the bulk add marked.
    import time
    phase("deploy step start")
    problematic_index.prepare_for_serving(repository)
    phase("deploy step done")
    _assert_read_is_a_full_rebuild(fixture)
    phase("full-rebuild comparison done")
    _watcher_pass(fixture, active=[{**fixture.strays["A"], "title": title}])
    with psycopg.connect(fixture.database_url, row_factory=dict_row, autocommit=True) as connection:
        library_id = _library_id(fixture)
        groups = connection.execute(
            problematic_index._MARKED_GROUPS_SQL, {"library_id": library_id, "after": "", "limit": 100},
        ).fetchall()
        assert len(groups) == 1
        before = _table_rows(fixture, connection)
        phase("drain start")
        problematic_index._drain_groups(repository, connection, library_id, groups)
        phase("drain done")
        after = _table_rows(fixture, connection)
    return {table: (after[table][0] - before.get(table, (0, 0))[0], after[table][1] - before.get(table, (0, 0))[1])
            for table in after if after[table] != before.get(table)}


def _seed_loose_files(fixture, prefix, count):
    """``count`` loose files, each in a folder of its own, in one INSERT per table (generate_series): clones
    of stray A's track and file rows, every column but the identity and generated ones read from the catalog.
    Every row trigger still fires; only the per-file scan path is skipped."""
    source_path = fixture.strays["A"]["path"]

    def columns(connection, table):
        return [row["column_name"] for row in connection.execute(
            """select column_name from information_schema.columns
               where table_schema = 'library' and table_name = %s
                 and is_generated = 'NEVER' and is_identity = 'NO' order by ordinal_position""", (table,)).fetchall()]

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        track_columns, file_columns = columns(connection, "local_tracks"), columns(connection, "local_track_files")
        source = connection.execute(
            "select id, track_id from library.local_track_files where private_path = %s", (source_path,)).fetchone()
        folder = "'" + prefix + " ' || lpad(n::text, 4, '0')"
        track_values = ", ".join(
            f"source.track_key || '::{prefix}::' || n" if column == "track_key" else f"source.{column}"
            for column in track_columns)
        connection.execute(
            f"""insert into library.local_tracks ({", ".join(track_columns)})
                select {track_values} from library.local_tracks source, generate_series(1, %(count)s) n
                where source.id = %(track)s""",
            {"count": count, "track": source["track_id"]})
        overrides = {
            "track_id": "tracks.id",
            "private_path": f"replace(source.private_path, 'Strays A', {folder})",
            "relative_path": f"replace(source.relative_path, 'Strays A', {folder})",
        }
        file_values = ", ".join(overrides.get(column, f"source.{column}") for column in file_columns)
        connection.execute(
            f"""insert into library.local_track_files ({", ".join(file_columns)})
                select {file_values}
                from library.local_track_files source
                cross join generate_series(1, %(count)s) n
                join library.local_tracks tracks on tracks.track_key = (
                  select track_key from library.local_tracks where id = source.track_id) || '::{prefix}::' || n
                where source.id = %(file)s""",
            {"count": count, "file": source["id"]})
    _finish_live_reconciliation(fixture.config)  # what production publishes after such a write


def test_live_one_loose_edit_drains_the_same_rows_at_20_and_2000_loose_tracks(loose_library):
    """6.5's fourth condition, counted from the database's own table statistics. Seeding is set-based."""
    import faulthandler
    import sys
    import time

    # Fail fast: a hang dumps every thread's stack and ends the run instead of using up the slot.
    faulthandler.dump_traceback_later(600, exit=True)
    fixture = loose_library
    began = time.perf_counter()

    def phase(name):
        print(f"timing: {name} at {time.perf_counter() - began:.1f} s", file=sys.stderr, flush=True)

    try:
        _seed_loose_files(fixture, "Small", 17)
        phase("17 loose files seeded")
        small = _one_loose_edit_drain(fixture, "Edited at 20", phase)
        phase("drain at 20 done")
        _seed_loose_files(fixture, "Large", 2000)
        phase("2,000 loose files seeded")
        large = _one_loose_edit_drain(fixture, "Edited at 2020", phase)
        phase("drain at 2,020 done")
    finally:
        faulthandler.cancel_dump_traceback_later()

    totals = {name: (sum(read for read, _ in rows.values()), sum(written for _, written in rows.values()))
              for name, rows in (("20", small), ("2020", large))}
    print("drain contract (rows read, rows written):", totals, "per table at 20:", small, "at 2020:", large,
          "ignored_repairs read:", small.get("ignored_repairs", (0, 0))[0], large.get("ignored_repairs", (0, 0))[0])
    assert abs(totals["2020"][0] - totals["20"][0]) <= 25, f"Rows read grew with the library: {small} vs {large}."
    assert totals["2020"][1] == totals["20"][1], f"Rows written grew with the library: {small} vs {large}."


# Rows a 200-folder batch's loader may read beyond the same batch at a 10x larger library: index pages and the
# bootstrap rows, never a pass over the library's tracks, files or overrides.
_BATCH_ROWS_READ_SLACK = 50
# Shared buffers the batch's override step may touch in one statement (6.5): one pass over the table, or about
# three buffers per batch key for index probes (index root and leaf, heap page), whichever is larger, plus this.
_OVERRIDE_BUFFERS_PER_KEY = 3
_OVERRIDE_BUFFERS_CONSTANT = 8
# The first 500-folder batch of a drain right after a bulk add, with no statistics, took over 120 s before.
_FIRST_BATCH_SECONDS = 5.0
_TABLE_ROWS_READ_SQL = """
    select relname, coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) as rows
    from pg_stat_xact_user_tables where schemaname = 'library'
"""


class _ExplainingConnection:
    """The drain's own connection inside its own transaction. For the candidate statement it first runs
    EXPLAIN (ANALYZE, BUFFERS), so the plan checked is the executed one, then counts the table rows the real
    run alone reads, per table, from pg_stat_xact_user_tables: this transaction's own counts, no stats flush
    to wait for, nothing from other statements."""

    def __init__(self, connection, plans, rows_read):
        self._connection, self._plans, self._rows_read = connection, plans, rows_read

    def _table_rows(self):
        return {row["relname"]: int(row["rows"]) for row in self._connection.execute(_TABLE_ROWS_READ_SQL).fetchall()}

    def execute(self, sql, params=None):
        if "eligible_track_file_ids" not in str(sql):
            return self._connection.execute(sql, params)
        self._plans.append(
            self._connection.execute("explain (analyze, buffers, format json) " + sql, params).fetchone())
        before = self._table_rows()
        cursor = self._connection.execute(sql, params)
        after = self._table_rows()
        self._rows_read.update({table: after[table] - before.get(table, 0) for table in after})
        return cursor

    def __getattr__(self, name):
        return getattr(self._connection, name)


def _plan_nodes(plan):
    nodes = [plan]
    for child in plan.get("Plans", []):
        nodes.extend(_plan_nodes(child))
    return nodes


def _buffers(node):
    return node.get("Shared Hit Blocks", 0) + node.get("Shared Read Blocks", 0)


def _own_buffers(node):
    """A plan node's shared buffers without its InitPlan and SubPlan children's, which EXPLAIN counts in it.
    Its ordinary children (a Bitmap Index Scan under a Bitmap Heap Scan) stay: they are its own reads."""
    return _buffers(node) - sum(_buffers(child) for child in node.get("Plans", [])
                                if child.get("Parent Relationship") in ("InitPlan", "SubPlan"))


def _seed_overrides(fixture, prefix, count):
    """``count`` exception overrides on the prefix's loose files, by path, none with an exception type: the
    files stay membership problems and the override ranking has rows to rank."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            """insert into library.exception_overrides (library_id, track_id, track_key, override_payload)
               select tracks.library_id, tracks.id, files.private_path, '{"custom_collection_name": ""}'::jsonb
               from library.local_track_files files
               join library.local_tracks tracks on tracks.id = files.track_id
               where files.private_path like %(pattern)s
               order by files.id limit %(count)s""",
            {"pattern": f"%{prefix} %", "count": count})


@pytest.mark.parametrize("statistics", [False, True], ids=["never-analyzed", "analyzed"])
@pytest.mark.parametrize("overrides", [False, True], ids=["no-overrides", "overrides"])
def test_live_a_drain_batch_reads_only_its_folders_without_statistics(loose_library, overrides, statistics):
    """Case 55, plan-robust drain (6.5). Right after a bulk add of loose groups, before any ANALYZE (reltuples
    -1, asserted), and again with every table analyzed, a 200-folder batch's loader uses 0294's
    local_track_files_loose_group_idx, scans no track or file table sequentially, and reads the same number of
    table rows with 200 and 2,000 loose groups in the library, with or without about 1,000 exception overrides.
    The first 500-folder drain batch then finishes within _FIRST_BATCH_SECONDS. A statement timeout ends a bad
    plan fast."""
    import time

    import psycopg
    from psycopg.rows import dict_row

    from music_app.services import library_browse_postgres as browse, problematic_index

    fixture = loose_library
    tables = ("local_track_files", "local_tracks", "problematic_loose_groups", "exception_overrides")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for table in tables:  # this disposable database only: no ANALYZE may run behind the test
            connection.execute(f"alter table library.{table} set (autovacuum_enabled = false)")
    repository = browse.PostgresLibraryBrowseRepository({**fixture.config, problematic_index.ENABLED_KEY: "1"})
    library_id = _library_id(fixture)
    measured = {}

    def batch_rows_read(size):
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            if statistics:
                for table in tables:
                    connection.execute(f"analyze library.{table}")
            reltuples = {row["relname"]: float(row["reltuples"]) for row in connection.execute(
                "select relname, reltuples from pg_class where relnamespace = 'library'::regnamespace"
                " and relname = any(%s)", (list(tables[:3]),)).fetchall()}
            # The override table's real size in pages (not pg_class.relpages, which only ANALYZE updates).
            override_pages = int(connection.execute(
                "select pg_relation_size('library.exception_overrides')"
                " / current_setting('block_size')::bigint as pages").fetchone()["pages"])
            connection.execute("update library.problematic_loose_groups set marked_xid = pg_current_xact_id()")
        if statistics:
            assert -1.0 not in reltuples.values(), f"the tables must be analyzed: {reltuples}"
        else:
            assert set(reltuples.values()) == {-1.0}, f"the tables must have no statistics: {reltuples}"
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            folders = {(int(row["root_id"]), str(row["folder"])) for row in connection.execute(
                problematic_index._MARKED_GROUPS_SQL, {"library_id": library_id, "after": "", "limit": 200}).fetchall()}
        assert len(folders) == 200
        plans, rows_read = [], {}
        with psycopg.connect(fixture.database_url, row_factory=dict_row) as connection:
            connection.execute("set statement_timeout = '20s'")
            connection.commit()
            with connection.transaction(force_rollback=True):  # the measured statement's own transaction
                loaded = repository._load_problematic_loose_file_rows(
                    connection=_ExplainingConnection(connection, plans, rows_read), limit=None,
                    membership_folders=folders, all_roots=True)
        assert loaded, "the batch's loose files are loaded"
        nodes = _plan_nodes(plans[0]["QUERY PLAN"][0]["Plan"])
        assert any(node.get("Index Name") == "local_track_files_loose_group_idx" for node in nodes), (
            "the folder lookup uses 0294's index")
        # 6.5: no Seq Scan on the batch's tables at all, and none on exception_overrides inside a loop (once per
        # key): a single pass over it (a hash join) or index probes per key are both fine.
        sequential = [node["Relation Name"] for node in nodes
                      if node["Node Type"] == "Seq Scan" and node.get("Relation Name") in tables
                      and (node["Relation Name"] != "exception_overrides" or node.get("Actual Loops", 1) > 1)]
        assert sequential == [], f"no pass over a library table, none per key: {sequential}"
        ctes = {node["Subplan Name"]: node for node in nodes if str(node.get("Subplan Name", "")).startswith("CTE ")}
        assert ctes["CTE override_hits"]["Actual Loops"] == 1, "the batch's override step runs once"
        batch_keys = int(ctes["CTE batch_keys"]["Actual Rows"])
        # The array the override step builds is the batch's keys: never more than one drain batch.
        assert batch_keys <= problematic_index.BACKFILL_BATCH <= 500, (batch_keys, problematic_index.BACKFILL_BATCH)
        # Each branch (by path, by track id) reads exception_overrides once: one scan node, loops 1, whose OWN
        # shared buffers stay within max(the table's real pages, batch keys x 3) + 8. EXPLAIN counts a node's
        # InitPlan/SubPlan children in its buffers: the branch's array comes from an InitPlan that scans the
        # batch_keys CTE, which the plan attributes to the path branch. Those buffers belong to the batch's own
        # tables, bounded by the checks on them (no Seq Scan, rows-read growth), so they are subtracted here.
        override_scans = [node for node in nodes if node.get("Relation Name") == "exception_overrides"]
        assert len(override_scans) == 2, [node["Node Type"] for node in override_scans]
        branch_bound = max(override_pages, batch_keys * _OVERRIDE_BUFFERS_PER_KEY) + _OVERRIDE_BUFFERS_CONSTANT
        for node in override_scans:
            assert node.get("Actual Loops", 1) == 1, f"an override branch ran per key: {node['Node Type']}"
            assert _own_buffers(node) <= branch_bound, (
                f"an override branch touched {_own_buffers(node)} buffers of its own"
                f" ({override_pages} pages, {batch_keys} keys)")
        override_buffers = sum(_own_buffers(node) for node in override_scans)
        # Rows read, of the batch's own tables: the override step's reads are bounded by buffers above (one pass
        # over the table is allowed), so they are not in this count.
        measured[size] = sum(rows for table, rows in rows_read.items() if table != "exception_overrides")
        # Printed on its own, never summed, so a later regression in the override step is visible.
        print(f"[case55-drain-batch] statistics={statistics} overrides={overrides} size={size}"
              f" exception_overrides rows read: {rows_read.get('exception_overrides', 0)}"
              f" buffers: {override_buffers} (pages {override_pages}, keys {batch_keys})")

    _seed_loose_files(fixture, "Small", 200)
    if overrides:
        _seed_overrides(fixture, "Small", 100)
    batch_rows_read("200")
    _seed_loose_files(fixture, "Large", 1800)
    if overrides:
        _seed_overrides(fixture, "Large", 900)
    batch_rows_read("2000")
    print(f"[case55-drain-batch] statistics={statistics} overrides={overrides}"
          f" rows read for a 200-folder batch: {measured}")
    assert abs(measured["2000"] - measured["200"]) <= _BATCH_ROWS_READ_SLACK, (
        f"the batch read grew with the library: {measured}")

    with psycopg.connect(fixture.database_url, row_factory=dict_row, autocommit=True) as connection:
        connection.execute("set statement_timeout = '20s'")
        groups = connection.execute(problematic_index._MARKED_GROUPS_SQL,
                                    {"library_id": library_id, "after": "", "limit": problematic_index.BACKFILL_BATCH}).fetchall()
        assert len(groups) == problematic_index.BACKFILL_BATCH
        started = time.perf_counter()
        problematic_index._drain_groups(repository, connection, library_id, groups)
        seconds = time.perf_counter() - started
    print(f"[case55-drain-batch] statistics={statistics} overrides={overrides}"
          f" first {len(groups)}-folder drain batch: {seconds:.2f} s")
    assert seconds < _FIRST_BATCH_SECONDS, f"the first drain batch took {seconds:.1f} s"


def test_no_app_code_deletes_a_library_root():
    """Settings only deactivates a root; nothing deletes one. A root deleted by hand leaves its loose items
    stored but unserved (the read joins active roots). A delete path in the app would need to remove that
    root's index items in its transaction first (6.5's backlog: an FK with ON DELETE CASCADE)."""
    import re
    from pathlib import Path

    app = Path(__file__).resolve().parents[2] / "music_app"
    deleting = re.compile(r"delete\s+from\s+(?:only\s+)?library\.library_roots\b", re.IGNORECASE)
    offenders = [str(path.relative_to(app)) for path in app.rglob("*.py")
                 if deleting.search(path.read_text(encoding="utf-8", errors="replace"))]
    assert offenders == []


def _dirty_albums(fixture):
    return {row["title"] for row in _rows(fixture, """
        select albums.title from library.problematic_index_dirty_albums dirty
        join library.local_albums albums on albums.id = dirty.album_id""")}


def _broken_item(fixture, broken):
    [item] = [item for item in _loose_items(fixture).values() if broken["path"] in item["track_paths"]]
    return item


def test_live_a_broken_file_is_a_duplicate_while_one_good_copy_lies_beside_it(loose_library):
    from music_app.services import library_browse_postgres as browse

    fixture = loose_library
    broken = {**fixture.stray("Strays D", title="01 - Harbor"), "size": 0}
    good = fixture.entry("Owner/Strays D/01 Harbor.flac", album="Good Album")

    def settle(*active, deleted=()):
        _watcher_pass(fixture, active=active, deleted=deleted)
        marked = _marked_groups(fixture)
        _finish_live_reconciliation(fixture.config)
        _assert_read_is_a_full_rebuild(fixture)
        reasons = _broken_item(fixture, broken)["problem_reasons"]
        assert "Broken Files" in reasons
        return "strays d" in marked, "Duplicate files" in reasons

    assert settle(broken) == (True, False), "No good file lies beside it."
    other = fixture.entry("Owner/Strays D/02 - Lantern.flac", album="Other Album")
    assert settle(other) == (False, False), "Another song's file is no copy: nothing changed for this entry."
    assert settle({**other, "size": 0}) == (False, False), "Nor when it breaks."
    assert settle(good) == (True, True), "The good copy arrived."

    detail = browse.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": fixture.database_url, "ALBUM_HAVEN_PROBLEMATIC_INDEX_ENABLED": "1",
    }).build_problematic_file_detail_payload(_broken_item(fixture, broken)["key"])
    assert [track["path"] for source in detail["duplicate_sources"] for track in source["tracks"]] == [
        broken["path"], good["path"]]
    [good_item] = [item for item in _indexed_problematic_items(fixture.database_url, limit=50)
                   if item["name"] == "Good Album"]
    assert not {"Duplicate files", "Broken Files"} & set(good_item["problem_reasons"])

    assert settle({**good, "title": "Other tag"}) == (False, True), "A tag save looks at no folder."
    assert settle({**fixture.strays["A"], "size": 7}) == (False, True), "Another folder's change marks nothing here."
    assert settle({**good, "size": 0}) == (True, False), "The good copy broke."
    assert settle(good) == (True, True), "It was mended."
    assert settle(deleted=[good["path"]]) == (True, False), "It was removed."


def test_live_every_album_of_a_folder_learns_that_the_folder_holds_several_or_no_longer_does(loose_library):
    """Each step changes one album or one loose song; what the folder holds is said of all its albums."""
    fixture = loose_library
    mixed_reason = "Mixed album metadata in one folder"
    first = fixture.entry("Owner/Shelf/First - 01.flac", album="First Album")
    second = fixture.entry("Owner/Shelf/Second - 01.flac", album="Second Album")
    unfinished = {**fixture.entry("Owner/Shelf/Third - 05.flac", album="Third Album"), "track_number": 5}
    loose = {**fixture.entry("Owner/Shelf/stray.flac", artist=""), "album": "", "album_artist": ""}

    def settle(*active, deleted=()):
        _watcher_pass(fixture, active=active, deleted=deleted)
        _finish_live_reconciliation(fixture.config)
        _assert_read_is_a_full_rebuild(fixture)
        return {item["name"] for item in _indexed_problematic_items(fixture.database_url, limit=50)
                if mixed_reason in item["problem_reasons"]}

    both = {"First Album", "Second Album"}
    assert settle(first) == set()
    assert settle(second) == both, "the album that was there first learns it too"
    assert settle(deleted=[second["path"]]) == set(), "alone again"
    assert settle(second) == both
    assert settle(unfinished) == set(), "an incomplete album makes the folder a collection"
    assert settle(deleted=[unfinished["path"]]) == both, "and it is gone"
    assert settle(loose) == set(), "so does a song without an album"
    assert settle(deleted=[loose["path"]]) == both


def test_live_an_album_behind_many_loose_songs_of_its_folder_learns_that_another_album_left(loose_library):
    """Loose songs with an album tag make the folder no collection, and they may all lie before the albums' files."""
    fixture = loose_library
    _watcher_pass(fixture, active=[fixture.stray("Shelf", title=f"00 stray {number:02d}") for number in range(25)])
    unfinished = {**fixture.entry("Owner/Shelf/Third - 05.flac", album="Third Album"), "track_number": 5}
    _watcher_pass(fixture, active=[
        unfinished, *(fixture.entry(f"Owner/Shelf/{name} - 01.flac", album=f"{name} Album") for name in ("First", "Second"))])

    def mixed():
        _finish_live_reconciliation(fixture.config)
        _assert_read_is_a_full_rebuild(fixture)
        return {item["name"] for item in _indexed_problematic_items(fixture.database_url, limit=50)
                if "Mixed album metadata in one folder" in item["problem_reasons"]}

    assert mixed() == set()
    _watcher_pass(fixture, deleted=[unfinished["path"]])
    assert {"First Album", "Second Album"} <= mixed()


def test_live_a_broken_file_of_an_album_is_looked_at_again_when_another_album_s_file_arrives(loose_library):
    fixture = loose_library
    # No length, as every file without sound: only such a song's stored entry is opened for a read problem.
    broken = {**fixture.entry("Owner/Shared/02 - Harbor.flac", album="Broken Album"), "duration_seconds": None,
              "audio_read_problem": {"cause": "HeaderNotFoundError", "tags_read": True}}
    good = fixture.entry("Owner/Shared/02 Harbor.flac", album="Good Album")
    _watcher_pass(fixture, active=[broken])
    _finish_live_reconciliation(fixture.config)

    def reasons():
        [item] = [item for item in _indexed_problematic_items(fixture.database_url, limit=50)
                  if item["name"] == "Broken Album"]
        return set(item["problem_reasons"])

    assert "Broken Files" in reasons() and "Duplicate files" not in reasons()
    assert _dirty_albums(fixture) == set()
    _watcher_pass(fixture, active=[good])
    assert _dirty_albums(fixture) == {"Broken Album", "Good Album"}
    _finish_live_reconciliation(fixture.config)
    assert {"Broken Files", "Duplicate files"} <= reasons()
    _assert_read_is_a_full_rebuild(fixture)


def test_live_folders_without_a_broken_file_cost_the_broken_file_trigger_no_file_read(loose_library):
    """Each folder asks the index of the broken files by its key: neither its own files are read nor the broken files
    of other folders, however many there are."""
    fixture = loose_library
    _watcher_pass(fixture, active=[{**fixture.stray("Strays D", title="01 - Harbor"), "size": 0}])
    _assert_read_is_a_full_rebuild(fixture)
    _seed_loose_files(fixture, "Many", 400)
    _seed_loose_files(fixture, "Elsewhere", 20)
    _rows(fixture, "update library.local_track_files set file_size_bytes = 0"
                   " where scan_physical_parent ilike %s", ("%/elsewhere%",))
    assert _rows(fixture, "select count(*) as n from library.local_track_files where file_size_bytes = 0")[0]["n"] == 21
    marked = _marked_groups(fixture)  # the new folders, waiting for the background
    assert "strays d" not in marked
    read = {}
    for named in ("Many%", "Strays D"):
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute("set local enable_seqscan = off")  # a fixture this small is read whole otherwise
            folders = connection.execute("""
                select array_agg(library_root_id) as roots, array_agg(scan_physical_parent) as names
                from library.local_track_files where scan_physical_parent ilike '%%/' || %s""", (named,)).fetchone()
            # The files, and the songs of the broken ones among them.
            rows = """select coalesce(sum(coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0)), 0)::integer as n
                      from pg_stat_xact_user_tables
                      where relid in ('library.local_track_files'::regclass, 'library.local_tracks'::regclass)"""
            before = connection.execute(rows).fetchone()["n"]
            connection.execute("select library.mark_broken_files_of_folders(%s, %s, %s)", (
                folders["roots"], folders["names"], [f"{name}/1. Harbor.flac" for name in folders["names"]]))
            read[len(folders["names"])] = connection.execute(rows).fetchone()["n"] - before
    assert read == {400: 0, 1: 2}, "one broken file and its song"
    assert _marked_groups(fixture) - marked == _named("Strays D")


_COMPANION_TRIGGERS = tuple(f"local_track_files_broken_companion_{event}" for event in ("added", "removed", "changed"))
_NEW_FILES_SQL = """
    insert into library.local_track_files (track_id, library_root_id, private_path, file_size_bytes, metadata)
    select tracks.id, %(root)s, %(base)s || albums.album_key || '/' || tracks.track_number || '.flac', 1000,
      jsonb_build_object('scan_cache', jsonb_build_object('stale', false, 'file_entry',
        jsonb_build_object('album', albums.title, 'title', tracks.title, 'artist', 'Owner')))
    from library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id
    where albums.album_key = any(%(keys)s)"""
_RETAG_SQL = """
    update library.local_track_files
    set metadata = jsonb_set(metadata, '{scan_cache,file_entry,title}', '"Another title"')
    where private_path = any(%(paths)s)"""
_REMOVE_SQL = "delete from library.local_track_files where private_path = any(%(paths)s)"


def test_live_the_broken_file_triggers_run_once_per_statement_of_a_save_or_a_scan_page(loose_library, record_property):
    """One call for one file or 504, marking nothing where no file is broken. The times with and without the triggers
    are recorded in the test report, not judged: a runner's clock is no contract."""
    import statistics
    import time

    fixture = loose_library
    root = _rows(fixture, "select id, library_id from library.library_roots where root_path = %s",
                 (fixture.roots[0]["path"],))[0]
    base = fixture.roots[0]["path"].replace("\\", "/") + "/Cost/"
    keys = [f"cost-{number}" for number in range(243)]  # the last one's folder also holds 500 loose songs
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        artist = connection.execute(
            "insert into library.local_artists (library_id, artist_key, name) values (%s, 'cost', 'Cost') returning id",
            (root["library_id"],)).fetchone()["id"]
        connection.execute("""
            insert into library.local_albums (library_id, artist_id, album_key, title, release_year)
            select %s, %s, key, key, 2001 from unnest(%s::text[]) key""", (root["library_id"], artist, keys))
        connection.execute("""
            insert into library.local_tracks
              (library_id, album_id, artist_id, track_key, title, disc_number, track_number, duration_seconds)
            select library_id, id, artist_id, album_key || '-' || n, 'Song ' || n, 1, n, 200
            from library.local_albums, generate_series(1, 12) n where album_key = any(%s)""", (keys,))
        connection.execute(_NEW_FILES_SQL, {"root": root["id"], "base": base, "keys": keys[:200]})
        # The loose songs first, so that they lie before the album's files.
        connection.execute("""
            with songs as (
              insert into library.local_tracks (library_id, artist_id, track_key, title, duration_seconds)
              select %(library)s, %(artist)s, 'cost-stray-' || n, 'Stray ' || n, 200 from generate_series(1, 500) n
              returning id, title)
            insert into library.local_track_files (track_id, library_root_id, private_path, file_size_bytes, metadata)
            select songs.id, %(root)s, %(folder)s || songs.title || '.flac', 1000,
              jsonb_build_object('scan_cache', jsonb_build_object('stale', false, 'file_entry', jsonb_build_object(
                'album', 'Strays', 'title', songs.title, 'local_album_membership_problem', 'Missing artist')))
            from songs""", {"library": root["library_id"], "artist": artist, "root": root["id"],
                            "folder": f"{base}{keys[242]}/"})
        connection.execute(_NEW_FILES_SQL, {"root": root["id"], "base": base, "keys": keys[242:]})

    def paths(count):
        return [f"{base}{keys[number // 12]}/{number % 12 + 1}.flac" for number in range(count)]

    statements = {
        "tag save, 1 file": (_RETAG_SQL, {"paths": paths(1)}, 1, "changed"),
        "scan page, 504 files read again": (_RETAG_SQL, {"paths": paths(504)}, 504, "changed"),
        "scan page, 504 new files": (_NEW_FILES_SQL, {"root": root["id"], "base": base, "keys": keys[200:242]}, 504, "added"),
        "removal, 1 file of an album beside 500 loose songs": (
            _REMOVE_SQL, {"paths": [f"{base}{keys[242]}/1.flac"]}, 1, "removed"),
        "removal, 1 file of each of 42 folders": (_REMOVE_SQL, {"paths": paths(504)[::12]}, 42, "removed"),
        "removal, all 504 files of 42 folders": (_REMOVE_SQL, {"paths": paths(504)}, 504, "removed"),
    }
    for name, (sql, params, rows, event) in statements.items():
        took = {True: [], False: []}
        for run in range(22):
            enabled = run % 2 == 0
            with isolatedPostgres._connect(fixture.setup_url) as connection:
                for trigger in _COMPANION_TRIGGERS:
                    connection.execute(f"alter table library.local_track_files {'enable' if enabled else 'disable'} trigger {trigger}")
                started = time.perf_counter()
                assert connection.execute(sql, params).rowcount == rows
                took[enabled].append((time.perf_counter() - started) * 1000)
                connection.rollback()
        for enabled, label in ((False, "without"), (True, "with")):
            kept = sorted(took[enabled][1:])
            record_property(f"{name}, {label} the triggers",
                            f"median {statistics.median(kept):.2f} ms ({kept[0]:.2f}-{kept[-1]:.2f})")
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            marks = "select count(*) as n from library.problematic_loose_groups where marked_xid is not null"
            before = connection.execute(marks).fetchone()["n"]
            [plan] = next(iter(connection.execute("explain (analyze, format json) " + sql, params).fetchone().values()))
            [fired] = [item for item in plan["Triggers"] if item["Trigger Name"] in _COMPANION_TRIGGERS]
            assert (fired["Trigger Name"], fired["Calls"]) == (f"local_track_files_broken_companion_{event}", 1)
            assert connection.execute(marks).fetchone()["n"] == before
            connection.rollback()
