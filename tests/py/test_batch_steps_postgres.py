"""Trial only, never merged: what a scan's batch does while it holds the publication lock, step by step, at 50, 100 and
200 albums with one changed song each, beside a full publication of the same library. Every case runs with the app's own
gallery patch and with the one that writes only the rows that differ. Made-up songs; GitHub only."""
from __future__ import annotations

import json
import os
from collections import defaultdict
from pathlib import Path
from statistics import median
from time import perf_counter

import psycopg
import pytest

from music_app.services import scan_cache_persistence as persistence
from music_app.services.edit_tag_timings import collect_persistence_stages
from music_app.services.scan_state import publish_scan_folders
from tests.e2e.support import isolatedPostgres
from tests.e2e.support.scanProbe import asked_by, target
from tests.py.test_isolated_postgres_live import _finish_live_startup, watcher_repair_inventory  # noqa: F401

ALBUMS, SONGS, ARTISTS = 4_000, 10, 400
ROUNDS = 4
SIZES = (50, 100, 200)
OUTPUT = Path(__file__).resolve().parents[2] / "test-results" / "regression-gates" / "batch-steps"
PATCH = "library.patch_gallery_membership"
ROWS_THAT_DIFFER = Path(__file__).with_name("batch_steps_rows_that_differ.sql")
SPENT: dict[str, list[float]] = defaultdict(lambda: [0, 0.0])


def _note(name: str, begun: float) -> None:
    SPENT[name][0] += 1
    SPENT[name][1] += (perf_counter() - begun) * 1000


class TimedCursor(psycopg.Cursor):
    def execute(self, query, *arguments, **options):
        begun = perf_counter()
        try:
            return super().execute(query, *arguments, **options)
        finally:
            _note(f"{asked_by()} | {target(query)}", begun)

    def executemany(self, query, *arguments, **options):
        begun = perf_counter()
        try:
            return super().executemany(query, *arguments, **options)
        finally:
            _note(f"{asked_by()} | many: {target(query)}", begun)


class TimedPipeline:
    """A pipeline's statements answer at its end, so the wait there is counted under the app's function."""

    def __init__(self, pipeline, name):
        self.pipeline, self.name = pipeline, name

    def __enter__(self):
        return self.pipeline.__enter__()

    def __exit__(self, *error):
        begun = perf_counter()
        try:
            return self.pipeline.__exit__(*error)
        finally:
            _note(f"{self.name} | end of a pipeline", begun)


class Session:
    """Lends one open connection again and again, as the app's pool does: a block ends its transaction only."""

    def __init__(self, url):
        self.connection = isolatedPostgres._connect(url)
        self.connection.cursor_factory = TimedCursor
        opened = self.connection.pipeline
        self.connection.pipeline = lambda: TimedPipeline(opened(), asked_by())

    def __call__(self, *_arguments, **_options):
        return self

    def __enter__(self):
        return self.connection

    def __exit__(self, kind, _error, _trace):
        begun = perf_counter()
        self.connection.rollback() if kind else self.connection.commit()
        _note("commit", begun)


def _library(root: str) -> dict[int, dict[str, dict]]:
    """By album: ten albums an artist, the artist's albums beside each other, as the scan meets them."""
    albums = {}
    for album in range(ALBUMS):
        artist = f"Artist {album // (ALBUMS // ARTISTS):03d}"
        folder = Path(root) / artist / f"Album {album:04d}"
        albums[album] = {
            str(folder / f"{number:02d}.flac"): {
                "path": str(folder / f"{number:02d}.flac"), "mtime": 1_700_000_000.0, "size": 5000,
                "album": f"Album {album:04d}", "album_artist": artist, "artist": artist, "title": f"Song {number}",
                "track_number": number, "disc_number": 1, "duration_seconds": 200, "year": 1970 + album % 50,
                "edition": "", "genre": "Rock", "album_rating": 0, "library_root_id": "repair-main",
                "library_root_category": "main_library", "exception_type": None}
            for number in range(1, SONGS + 1)}
    return albums


def _counters(connection) -> dict[str, tuple]:
    """What the server counted so far: each function's calls and ms, each table's written rows."""
    connection.execute("select pg_stat_force_next_flush()")
    connection.commit()
    found = {f"function {row['name']}": (row["calls"], row["total_time"], row["self_time"]) for row in connection.execute(
        "select schemaname || '.' || funcname as name, sum(calls) as calls, sum(total_time) as total_time,"
        " sum(self_time) as self_time from pg_stat_user_functions group by 1").fetchall()}
    found.update({f"table {row['name']}": (row["i"], row["u"], row["d"]) for row in connection.execute(
        "select schemaname || '.' || relname as name, n_tup_ins as i, n_tup_upd as u, n_tup_del as d"
        " from pg_stat_user_tables").fetchall()})
    connection.commit()
    return {name: tuple(float(value or 0) for value in values) for name, values in found.items()}


_WATCH_ROWS = """
create schema batch_rows;
create table batch_rows.written (seen text, operation text, columns text, row_hash text);
create index on batch_rows.written (seen, operation, row_hash);
create function batch_rows.note() returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  before_row jsonb := case when tg_op <> 'INSERT' then to_jsonb(old) end;
  after_row jsonb := case when tg_op <> 'DELETE' then to_jsonb(new) end;
begin
  insert into batch_rows.written select tg_table_name, tg_op,
    case when tg_op = 'UPDATE' then (select coalesce(string_agg(key, ',' order by key), '')
      from jsonb_each(after_row) as changed(key, value) where value is distinct from before_row -> key) end,
    case when tg_op <> 'UPDATE' then md5((coalesce(after_row, before_row) - 'id' - 'created_at' - 'updated_at')::text) end;
  return null;
end $$;
do $$ declare one record; begin
  for one in select c.oid::regclass as name from pg_class c join pg_namespace n on n.oid = c.relnamespace
             where n.nspname = 'library' and c.relkind = 'r' loop
    execute format('create trigger zz_batch_rows after insert or update or delete on %s
                    for each row execute function batch_rows.note()', one.name);
  end loop;
end $$;
"""


@pytest.mark.skipif(os.environ.get("GITHUB_ACTIONS") != "true", reason="a measurement for GitHub runners")
def test_batch_steps(watcher_repair_inventory, capsys):  # noqa: F811
    from music_app.services.scoped_relation_projection import ensure_pending_relation_projection_ready

    fixture = watcher_repair_inventory
    roots = {item["id"] for item in fixture.roots}
    library = _library(fixture.roots[0]["path"])
    results: list[dict] = []
    OUTPUT.mkdir(parents=True, exist_ok=True)

    def say(text: str) -> None:
        with capsys.disabled():
            print(f"[batch-steps] {text}", flush=True)

    def whole() -> dict[str, dict]:
        return {path: entry for songs in library.values() for path, entry in songs.items()}

    begun = perf_counter()
    fixture.adapter.save_snapshot(whole(), "watcher-repair", 1.0, observed_library_root_ids=roots)
    _finish_live_startup(fixture.config)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.autocommit = True
        connection.execute("analyze")
        name = connection.execute("select quote_ident(current_database()) as name").fetchone()["name"]
        connection.execute(f"alter database {name} set track_functions = 'all'")
        own = connection.execute(
            "select pg_get_functiondef(oid) as text from pg_proc where oid = to_regproc(%s)", (PATCH,)).fetchone()["text"]
        headers = connection.execute("select count(*) as n from library.gallery_membership_headers").fetchone()["n"]
    say(f"{ALBUMS * SONGS} songs, {ALBUMS} albums, {headers} gallery views ready in {perf_counter() - begun:.0f} s")
    patches = {"own patch": own, "rows that differ": ROWS_THAT_DIFFER.read_text(encoding="utf-8")}

    def install(patch: str) -> None:
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute(patches[patch])
            connection.commit()

    session = Session(fixture.runtime_url)
    adapter = persistence.PostgresScanCacheAdapter(fixture.config, connect=session)
    version = 0

    def change(albums) -> dict[str, dict]:
        """One song of each album gets a new title; the batch brings every song of the folder."""
        nonlocal version
        version += 1
        brought = {}
        for album in albums:
            path = next(iter(library[album]))
            library[album][path] = {**library[album][path], "title": f"Title {version}",
                                    "mtime": 1_700_000_000.0 + version}
            brought.update(library[album])
        return brought

    def run(name: str, albums: int, publish, timed: bool = True) -> None:
        before = _counters(session.connection) if timed else {}
        SPENT.clear()
        with collect_persistence_stages() as stages:
            started = perf_counter()
            publish()
            seconds = perf_counter() - started
        statements = {key: list(value) for key, value in SPENT.items()}
        if timed:
            counted = {key: [new - old for new, old in zip(values, before.get(key, (0, 0, 0)))]
                       for key, values in _counters(session.connection).items()}
            results.append({"case": name, "albums": albums, "ms": seconds * 1000, "stages": dict(stages),
                            "statements": statements,
                            "counted": {key: values for key, values in counted.items() if any(values)}})
        started = perf_counter()
        ensure_pending_relation_projection_ready(fixture.config)
        if timed:
            say(f"{name}: {seconds:.2f} s, {seconds * 1000 / albums:.1f} ms an album, afterwards "
                f"{perf_counter() - started:.2f} s")

    def batch(albums):
        at_start = whole()
        brought = change(albums)

        def publish():
            result = publish_scan_folders(
                adapter.persist_targeted_inventory_mutation, "repair-main", brought, None, at_start=at_start)
            assert len(result["affected_album_keys"]) == len(albums), "the batch must publish its own albums"

        return publish

    def full(albums):
        change(albums)
        entries = whole()
        return lambda: adapter.save_snapshot(entries, "watcher-repair", 2.0, observed_library_root_ids=roots)

    def beside(turn: int, size: int) -> range:
        first = (turn * 400) % (ALBUMS - size)
        return range(first, first + size)

    def one_an_artist(turn: int) -> range:
        return range(turn % 10, 200 * 10 + turn % 10, 10)

    def report(name: str) -> None:
        mine = [one for one in results if one["case"] == name]
        if not mine:
            return
        albums = mine[0]["albums"]
        say(f"== {name}: median {median(one['ms'] for one in mine):.0f} ms of {len(mine)}, "
            f"{[round(one['ms']) for one in mine]}")
        middle = lambda read: median(read(one) for one in mine)  # noqa: E731
        for title, key, value, least in (("step", "stages", lambda entry: entry, 5), ("statement", "statements", lambda entry: entry[1], 10)):
            names = {item for one in mine for item in one[key]}
            rows = sorted(((middle(lambda one: value(one[key][item]) if item in one[key] else 0), item) for item in names), reverse=True)
            if key == "statements":
                say(f"  in statements {middle(lambda one: sum(entry[1] for entry in one[key].values())):.0f} ms")
            for ms, item in rows[:26]:
                if ms >= least:
                    calls = f" {middle(lambda one: one[key].get(item, [0])[0]):.0f}x" if key == "statements" else ""
                    say(f"  {title} {ms:8.1f} ms {ms / albums:6.2f} an album{calls} {item}")
        names = {item for one in mine for item in one["counted"]}
        at = lambda item, place: middle(lambda one: one["counted"].get(item, (0, 0, 0))[place])  # noqa: E731
        for item in sorted((item for item in names if item.startswith("function ")), key=lambda item: -at(item, 2))[:22]:
            if at(item, 1) >= 5:
                say(f"  {item}: {at(item, 0):.0f} calls, {at(item, 1):.1f} ms, its own {at(item, 2):.1f} ms")
        for item in sorted(item for item in names if item.startswith("table ")):
            rows = [at(item, place) for place in range(3)]
            if sum(rows) >= 1:
                say(f"  {item}: rows inserted {rows[0]:.0f}, updated {rows[1]:.0f}, deleted {rows[2]:.0f}, "
                    f"{sum(rows) / albums:.1f} an album")

    names = [f"{size} albums" for size in SIZES] + ["200 albums of 200 artists", "full publication, 200 albums changed"]
    try:
        for turn in range(ROUNDS):
            for patch in (list(patches) if turn % 2 == 0 else list(reversed(patches))):
                install(patch)
                run("warm", 50, batch(beside(9, 50)), timed=False)  # a replaced function is planned again
                for size in (SIZES if turn % 2 == 0 else tuple(reversed(SIZES))):
                    run(f"{size} albums, {patch}", size, batch(beside(turn, size)))
                run(f"200 albums of 200 artists, {patch}", 200, batch(one_an_artist(turn)))
                run(f"full publication, 200 albums changed, {patch}", ALBUMS, full(beside(turn + 4, 200)))
        for name in names:
            for patch in patches:
                report(f"{name}, {patch}")
        install("own patch")
        # Not timed: a trigger on every table says which of the written rows really differ, and in which columns.
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute(_WATCH_ROWS)
            connection.commit()
        for size in SIZES:
            run("rows", size, batch(beside(5, size)), timed=False)
            with isolatedPostgres._connect(fixture.setup_url) as connection:
                updated = connection.execute(
                    "select seen, columns, count(*) as n from batch_rows.written where operation = 'UPDATE'"
                    " group by 1, 2 order by 1, 3 desc").fetchall()
                replaced = connection.execute(
                    "select seen, count(*) filter (where operation = 'DELETE') as deleted,"
                    " count(*) filter (where operation = 'INSERT') as inserted,"
                    " count(distinct row_hash) filter (where operation = 'DELETE' and exists (select 1 from batch_rows.written other"
                    "   where other.seen = written.seen and other.operation = 'INSERT' and other.row_hash = written.row_hash)) as same"
                    " from batch_rows.written where operation <> 'UPDATE' group by 1 order by 1").fetchall()
                connection.execute("truncate batch_rows.written")
                connection.commit()
            say(f"== rows of {size} albums (with what follows the batch)")
            for row in updated:
                say(f"  updated {row['n']:6d} {row['seen']}: {row['columns'] or 'NOTHING DIFFERS'}"[:300])
            for row in replaced:
                say(f"  {row['seen']}: deleted {row['deleted']}, inserted {row['inserted']}, put back the same {row['same']}")
            results.append({"rows_of": size, "updated": updated, "replaced": replaced})
    finally:
        install("own patch")
        (OUTPUT / "batch-steps.json").write_text(json.dumps(results, indent=1, default=str), encoding="utf-8")
        session.connection.close()
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute("drop schema if exists batch_rows cascade")
            connection.commit()
