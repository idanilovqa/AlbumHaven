"""Measurement branch only, never for main. Where the gallery catch-up test's data building spends its reads: per
statement, per replay batch (250 albums), per planner state, at two sizes; judged by rows read, not by seconds.

Case: state:albums:relation read:option. The read is `before` (both compared CI runs had it) or `now` (this commit).
States (autovacuum off in all but the last):
  as-test    inventory: analyzed at 21 albums while the rows go in, vacuumed and analyzed after; relations: never
  stale      inventory as above; relations analyzed while the library had 21 albums
  stale-all  everything analyzed at 21 albums and never again (a library that then grew)
  none       nothing analyzed at any time
  fresh      inventory as above; relations analyzed again before every batch
  untouched  as-test with the server's own autovacuum, as the test itself runs in CI
Options: notrigger inserts the tracks without the journal trigger, noattention without the MusicBrainz counters; steps also times the rest of the test."""
import collections
import importlib.util
import re
import statistics
import sys
import threading
import time
from pathlib import Path

import psycopg
import psycopg.conninfo
import psycopg.sql
import pytest
from psycopg.rows import tuple_row

from tests.e2e.support import isolatedPostgres
from tests.py import test_edits_always_save_postgres as edits
from tests.py.test_edits_always_save_postgres import library  # noqa: F401
from tests.py.rows_probe_support import (CURES, Report, believes, countable, install_cure, plain_failure, set_autovacuum, spent_minutes,
                                         switch_off_triggers, uncountable)
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401

# The main question first (old against new read, without statistics, small against large), so a cancelled run answers it.
CASES = [tuple(case.split(":")) for case in """
none:1000:before none:1000:now none:4000:before none:4000:now
as-test:1000:before as-test:1000:now as-test:4000:before as-test:4000:now
untouched:14000:before:steps untouched:14000:now:steps
stale:1000:before stale:1000:now stale:4000:before stale:4000:now
stale-all:1000:before stale-all:1000:now stale-all:4000:before stale-all:4000:now
as-test:1000:now:notrigger as-test:4000:now:notrigger none:1000:now:notrigger none:4000:now:notrigger fresh:1000:before fresh:4000:before
untouched:4000:before:steps untouched:4000:now:steps as-test:14000:before as-test:14000:now
""".split()]
LIMIT_MINUTES = 110
RELATIONS = ("local_relation_album_facts", "local_relation_projection_entries", "local_relation_compatibility_entries",
             "local_relation_dirty_albums", "local_artist_search_projection",
             "local_artist_search_projection_current_entries", "local_album_featured_artists")
EXECUTE = psycopg.Cursor.execute
READS = """select relname, coalesce(seq_tup_read,0), coalesce(idx_tup_fetch,0) from pg_stat_xact_user_tables
           where schemaname='library' and coalesce(seq_tup_read,0)+coalesce(idx_tup_fetch,0)>0"""


def short(sql):
    return " ".join(sql.split())


def reads(connection):
    if not countable(connection):
        return {}
    return {name: (seq, idx) for name, seq, idx in EXECUTE(connection.cursor(row_factory=tuple_row), READS).fetchall()}


def explain(connection, sql, params):
    """EXPLAIN ANALYZE of the statement in a savepoint that is rolled back: the real call still runs after it."""
    raw = lambda q, p=None: EXECUTE(psycopg.ClientCursor(connection, row_factory=tuple_row), q, p)
    raw("savepoint probe")
    try:
        lines = [row[0] for row in raw("explain (analyze, buffers, timing off) " + sql, params).fetchall()]
    except Exception as error:
        lines = [f"no plan: {type(error).__name__}"]
    raw("rollback to savepoint probe")
    raw("release savepoint probe")
    return [re.sub(r"'(\{|\[).{80,}?(\}|\])'", "'...'", line)[:210] for line in lines]


def replay_case(library, monkeypatch, capfd, case, limit_minutes):
    out = Report("rows-replay", capfd)
    out(f"\n######## {':'.join(case)} after {spent_minutes():.1f} min")
    if spent_minutes() > limit_minutes:
        out("  NOT MEASURED: no time left")
        return
    state, albums, read, option = case[0], int(case[1]), case[2], (case[3] if len(case) > 3 else "")
    from music_app.services import relation_projection_postgres as relations, scoped_relation_projection as scoped
    from music_app.services.gallery_projection_postgres import ensure_gallery_projection_ready

    if read == "before":
        spec = importlib.util.spec_from_file_location("music_app.services.relation_read_before", Path(__file__).with_name("rows_probe_relation_read_before.py"))
        old = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, spec.name, old)
        spec.loader.exec_module(old)
        monkeypatch.setattr(relations, "load_scoped_relation_source_rows", old.load_scoped_relation_source_rows)
        monkeypatch.setattr(relations, "load_relation_source_rows_sql", old.load_relation_source_rows_sql)

    main = threading.get_ident()
    phase = {"name": None, "batch": 0}
    totals = collections.defaultdict(lambda: [0, 0.0, 0, collections.Counter()])   # (phase, sql) -> calls, s, rows, reads
    batches = collections.defaultdict(list)                                         # sql -> [(batch, inventory+relation rows)]
    plans = {}
    sample = {1, max(1, albums // 250 // 2), max(1, albums // 250 - 1)}

    def analyze(tables, verb="analyze"):
        during, phase["name"] = phase["name"], None  # this connection's own commit is not a batch
        with isolatedPostgres._connect(library.setup_url) as connection:
            connection.autocommit = True
            EXECUTE(connection.cursor(), f"{verb} " + ", ".join(tables))
        phase["name"] = during

    def measured(self, sql, params=None, **options):
        text = sql if isinstance(sql, str) else None
        connection = self.connection
        if phase["name"] is None or text is None or uncountable(text) or threading.get_ident() != main:
            return EXECUTE(self, sql, params, **options)
        flat = short(text)
        if phase["name"] == "insert" and flat.startswith("insert into library.local_"):
            before, began = reads(connection), time.perf_counter()
            lines = [row[0] for row in EXECUTE(psycopg.ClientCursor(connection, row_factory=tuple_row),
                                               "explain (analyze, buffers) " + text, params).fetchall()]
            took, after = time.perf_counter() - began, reads(connection)
            table = flat.split()[2]
            delta = {k: (v[0] - before.get(k, (0, 0))[0], v[1] - before.get(k, (0, 0))[1]) for k, v in after.items()}
            out(f"  INSERT {table}: {took:.2f} s; rows read (seq, index): "
                + ", ".join(f"{k} {v}" for k, v in sorted(delta.items()) if any(v)))
            for line in lines:
                out("      " + line[:190])
            return self
        if phase["name"] != "replay":
            return EXECUTE(self, sql, params, **options)
        watched = ("local_relation_album_facts" in flat or "_entries" in flat) and "&&" in flat
        if watched and phase["batch"] in sample and (flat, phase["batch"]) not in plans:
            plans[(flat, phase["batch"])] = explain(connection, text, params)
        before, began = reads(connection), time.perf_counter()
        result = EXECUTE(self, sql, params, **options)
        took, after = time.perf_counter() - began, reads(connection)
        record = totals[flat]
        record[0] += 1
        record[1] += took
        record[2] += max(self.rowcount, 0)
        read_now = 0
        for name, (seq, idx) in after.items():
            n = seq - before.get(name, (0, 0))[0] + idx - before.get(name, (0, 0))[1]
            if n > 0:
                record[3][name] += n
                read_now += n
        batches[flat].append((phase["batch"], read_now))
        return result

    commit = psycopg.Connection.commit

    def committed(self):
        result = commit(self)
        if phase["name"] == "replay" and threading.get_ident() == main:
            phase["batch"] += 1
            if state == "fresh":
                analyze([f"library.{table}" for table in RELATIONS])
        return result

    monkeypatch.setattr(psycopg.Cursor, "execute", measured)
    monkeypatch.setattr(psycopg.Connection, "commit", committed)
    growing = {"now": False}
    marks = []

    def vacuum_step(fixture):
        phase["name"] = None
        marks.append(("inserts committed", time.perf_counter()))
        if state == "none" or (state == "stale-all" and growing["now"]):
            return
        analyze(edits.INVENTORY_TABLES, "vacuum (analyze)")
        marks.append(("vacuum analyze", time.perf_counter()))

    def reconcile_step(config):
        if growing["now"]:
            out("  planner believes: " + believes(library.setup_url, (*edits.INVENTORY_TABLES, *RELATIONS)))
            phase.update(name="replay", batch=1)
            if state == "fresh":
                analyze([f"library.{table}" for table in RELATIONS])
        scoped.ensure_pending_relation_projection_ready(config)
        phase["name"] = None
        marks.append(("relation replay", time.perf_counter()))
        ensure_gallery_projection_ready(config)
        marks.append(("gallery ready", time.perf_counter()))

    monkeypatch.setattr(edits, "_vacuum_and_analyse", vacuum_step)
    monkeypatch.setattr(edits, "_finish_live_reconciliation", reconcile_step)

    with isolatedPostgres._connect(library.setup_url) as connection:
        set_autovacuum(connection, state == "untouched")
    edits._seed_albums(library, 20, tag="scale-20", analyse=True)
    if state in ("stale", "stale-all"):
        analyze([f"library.{table}" for table in RELATIONS])
    with isolatedPostgres._connect(library.setup_url) as connection:
        switch_off_triggers(connection, option)
    growing["now"] = True
    marks.clear()
    began = time.perf_counter()
    phase["name"] = "insert"
    try:
        edits._seed_albums(library, albums - 20, tag=f"scale-{albums}", analyse=True)
        phase["name"] = None
        if option == "steps":  # the rest of the test, for its share of the time
            from tests.py import test_gallery_membership_catch_up_postgres as catch_up
            catch_up._settle(library)
            marks.append(("settle", time.perf_counter()))
            with isolatedPostgres._connect(library.setup_url) as connection:
                connection.execute("delete from library.gallery_membership_entries")
                connection.execute("delete from library.gallery_membership_headers")
            catch_up._refresh_after_a_snapshot_save(library)
            marks.append(("whole build", time.perf_counter()))
            behind = catch_up._lag_one_common_header_the_log_covers(library, "Probe")
            marks.append(("lag one header", time.perf_counter()))
            catch_up._refresh_after_a_snapshot_save(library)
            marks.append(("measured refresh", time.perf_counter()))
            assert catch_up._headers(library)[behind] == catch_up._generation(library)
    except psycopg.errors.QueryCanceled:
        out(f"  STOPPED: one statement ran for 15 minutes in step {phase['name']}, batch {phase['batch']}")
        marks.append(("stopped", time.perf_counter()))
    phase["name"] = None

    last = began
    for name, at in marks:
        out(f"  STEP {name}: {at - last:.2f} s")
        last = at
    out(f"  STEP all: {last - began:.2f} s; replay batches: {phase['batch'] - 1}")
    ranked = sorted(totals.items(), key=lambda item: -sum(item[1][3].values()))
    for flat, (calls, took, rows, read) in ranked[:8]:
        out(f"  REPLAY {sum(read.values()):>10} rows read, {rows} returned, {calls} calls, {took:.2f} s: {flat[:70]} ... {flat[-80:]}")
        out(f"         by table: {dict(read.most_common(5))}")
        per = collections.Counter()
        for batch, n in batches[flat]:
            per[batch] += n
        out("         by batch: " + " ".join(str(per[b]) for b in sorted(per)))
    for flat, (calls, took, rows, read) in sorted(totals.items(), key=lambda item: -item[1][1])[:5]:
        out(f"  SLOWEST {took:.2f} s, {calls} calls: {flat[:70]} ... {flat[-60:]}")
    for (flat, batch), lines in plans.items():
        out(f"  PLAN batch {batch}: {flat[:60]} ... {flat[-90:]}")
        for line in lines[:16]:
            out("      " + line)


def body_of(option):
    """The two trigger functions' bodies in this case."""
    if option in CURES:
        return option
    return VARIANTS[option][1] if option in VARIANTS else "keyed" if option == "discard+keyed" else "base"


def begin(library, out, title, option, limit_minutes):
    """The case's heading, its triggers and its cure; False when its time is up."""
    out(f"\n######## {title} after {spent_minutes():.1f} min")
    if spent_minutes() > limit_minutes:
        out("  NOT MEASURED: no time left")
        return False
    with isolatedPostgres._connect(library.setup_url) as connection:
        set_autovacuum(connection, False)
        switch_off_triggers(connection, option)
    install_cure(library.setup_url, body_of(option))
    return True


def one_track_albums(library, count, title=""):
    entries = []
    for number in range(count):
        artist = f"Probe Artist {number:05}"
        entry = library.entry(f"{artist}/Probe Album {number:05}/01.flac", artist=artist, album=f"Probe Album {number:05}")
        entries.append({**entry, "album_artist": artist, **({"title": f"{title} {number:05}"} if title else {})})
    return [*library.tracks, *entries]


def saved(library, entries, **options):
    began = time.perf_counter()
    library.adapter.save_snapshot({entry["path"]: entry for entry in entries}, "watcher-repair", 2.0,
                                  observed_library_root_ids={root["id"] for root in library.roots}, **options)
    return time.perf_counter() - began


def reconciled(library):
    """What follows every scan save in the app: the next one is refused until then."""
    edits._finish_live_reconciliation(library.config)


def counted_save(library, monkeypatch, out, entries, shown=9):
    main, totals = threading.get_ident(), {}

    def measured(self, sql, params=None, **options):
        if not isinstance(sql, str) or uncountable(sql) or threading.get_ident() != main:
            return EXECUTE(self, sql, params, **options)
        before, began = reads(self.connection), time.perf_counter()
        result = EXECUTE(self, sql, params, **options)
        after = reads(self.connection)  # in a pipeline this read also waits for the statement
        record = totals.setdefault(short(sql), [0, 0.0, collections.Counter(), []])
        record[0] += 1
        record[1] += time.perf_counter() - began
        now = 0
        for name, (seq, idx) in after.items():
            for kind, n in (("seq", seq - before.get(name, (0, 0))[0]), ("index", idx - before.get(name, (0, 0))[1])):
                if n > 0:
                    record[2][f"{name} {kind}"] += n
                    now += n
        record[3].append(now)
        return result

    monkeypatch.setattr(psycopg.Cursor, "execute", measured)
    try:
        took = saved(library, entries)
    finally:
        monkeypatch.setattr(psycopg.Cursor, "execute", EXECUTE)
    out(f"  STEP save, counting included: {took:.2f} s; {sum(sum(r[2].values()) for r in totals.values())} rows read")
    for flat, (calls, spent, read, each) in sorted(totals.items(), key=lambda item: -sum(item[1][2].values()))[:shown]:
        target = re.search(r"insert into library\.(\w+)", flat)
        out(f"  SAVE {sum(read.values()):>10} rows read, {calls} calls, {spent:.2f} s: [{target.group(1) if target else '-'}] "
            f"{flat[:70]} ... {flat[-60:]}")
        out(f"         by table: {dict(read.most_common(8))}")
        out(f"         first, middle, last call: {each[0]}, {each[len(each) // 2]}, {each[-1]}")


# When the save analyzes which tables, in its own transaction: after `rows` rows of a table's upserts (None: after all).
ANALYZES = {
    "analyze": {"local_artists": ((None, ("local_artists",)),), "local_albums": ((None, ("local_albums",)),),
                "local_tracks": ((1000, ("local_tracks",)),), "local_track_files": ((1000, ("local_track_files",)),)},
    # Also early in the row-by-row loops, and the tables the triggers themselves fill.
    "analyze-wide": {
        "local_artists": ((None, ("local_artists",)),),
        "local_albums": ((100, ("local_albums", "local_relation_dirty_albums", "musicbrainz_artist_attention")),
                         (None, ("local_albums", "local_relation_dirty_albums", "musicbrainz_artist_attention"))),
        "local_album_featured_artists": ((100, ("local_album_featured_artists",)), (None, ("local_album_featured_artists",))),
        "local_tracks": ((1000, ("local_tracks",)),), "local_track_files": ((1000, ("local_track_files",)),)},
}


# The same points: through a function of the table owner, and without any right (only this connection's cached plans go).
ANALYZES["analyze-function"] = ANALYZES["discard"] = ANALYZES["discard+keyed"] = ANALYZES["analyze-wide"]
# The candidates of the second comparison. `late`: the two tables the album triggers fill, only after the album loop;
# `steps`: every row-by-row table again after 1,000 rows. Each: its points, the trigger functions' bodies, how it analyzes.
FILLED = ("local_relation_dirty_albums", "musicbrainz_artist_attention")
WIDE = ANALYZES["analyze-wide"]
LATE = {**WIDE, "local_albums": ((100, ("local_albums",)), (None, ("local_albums", *FILLED)))}
STEPS = {**WIDE, "local_albums": tuple((rows, ("local_albums", *FILLED)) for rows in (100, 1000, None)),
         "local_album_featured_artists": tuple((rows, ("local_album_featured_artists",)) for rows in (100, 1000, None))}
# One early step, at the size from which the planner prices the lookup by key below reading the whole table.
EARLY = {**WIDE, "local_albums": tuple((rows, ("local_albums", *FILLED)) for rows in (300, None)),
         "local_album_featured_artists": tuple((rows, ("local_album_featured_artists",)) for rows in (300, None))}
VARIANTS = {
    "early": (EARLY, "base", "grant"), "early+keyed": (EARLY, "keyed", "grant"), "early+function": (EARLY, "base", "function"),
    "late": (LATE, "base", "grant"), "steps": (STEPS, "base", "grant"), "wide+attention": (WIDE, "keyed-attention", "grant"),
    "late+keyed": (LATE, "keyed", "grant"), "steps+keyed": (STEPS, "keyed", "grant"),
    "steps+keyed+function": (STEPS, "keyed", "function"),
    "steps+function-missing": (STEPS, "base", "missing"), "steps+function-denied": (STEPS, "base", "denied"),
}
ANALYZES.update({name: variant[0] for name, variant in VARIANTS.items()})
BULK_ROWS, BULK_GROWTH = 500, 4  # a bulk load: more rows than this, and this many times what the planner assumes
ANALYZED = ("local_artists", "local_albums", "local_album_featured_artists", "local_tracks", "local_track_files",
            "local_relation_dirty_albums", "musicbrainz_artist_attention")
OWNER_FUNCTION = f"""create or replace function library.probe_analyze_bulk_loaded_tables() returns void language plpgsql
    security definer set search_path = pg_catalog as $$
    begin analyze {", ".join(f"library.{table}" for table in ANALYZED)}; end $$"""
KEYED_LOOKUP = re.compile(r"on bootstrap_context\.library_id = (library\.local_(?:artists|albums)\.library_id)\b")


def save_with_analyze(library, monkeypatch, out, name, granted=True, explains=None):
    """The candidate: save_snapshot's own batches, with ANALYZE between them. Returns the list its times go to."""
    from music_app.services import scan_cache_persistence as persistence

    points = ANALYZES[name]
    tables = sorted({table for steps in points.values() for _, names in steps for table in names})
    role = psycopg.conninfo.conninfo_to_dict(library.runtime_url)["user"]
    way = VARIANTS[name][2] if name in VARIANTS else "function" if name == "analyze-function" else "grant"
    by_grant = way == "grant" and not name.startswith("discard")
    scoped = {"now": False, "function": None}
    with isolatedPostgres._connect(library.setup_url) as connection:
        connection.execute("drop function if exists library.probe_analyze_bulk_loaded_tables()")
        if way in ("function", "denied"):
            EXECUTE(connection.cursor(), OWNER_FUNCTION)
            connection.execute("revoke all on function library.probe_analyze_bulk_loaded_tables() from public")
        if way == "function":
            connection.execute(psycopg.sql.SQL("grant execute on function library.probe_analyze_bulk_loaded_tables() to {}")
                               .format(psycopg.sql.Identifier(role)))
        for table in tables:
            granted = granted and by_grant
            connection.execute(psycopg.sql.SQL("{} maintain on library.{} {} {}").format(
                psycopg.sql.SQL("grant" if granted else "revoke"), psycopg.sql.Identifier(table),
                psycopg.sql.SQL("to" if granted else "from"), psycopg.sql.Identifier(role)))
    times = []

    def may_analyze(connection, table, rows):
        """The comparison's new candidates only: a bulk load alone, never a save of named files, and only with the right."""
        if name not in VARIANTS:
            return True
        if scoped["now"] or len(rows) <= BULK_ROWS:
            return False
        assumed = EXECUTE(connection.cursor(row_factory=tuple_row), "select reltuples from pg_class where oid = %s::regclass",
                          (f"library.{table}",)).fetchone()[0]
        if len(rows) <= BULK_GROWTH * assumed:
            return False
        if way != "grant" and scoped["function"] is None:
            scoped["function"] = EXECUTE(connection.cursor(row_factory=tuple_row), """select coalesce(has_function_privilege(
                to_regprocedure('library.probe_analyze_bulk_loaded_tables()'), 'execute'), false)""").fetchone()[0]
            if not scoped["function"]:
                out("  LOGGED: statistics are not refreshed during this bulk save: the function is missing or not granted")
        return way == "grant" or scoped["function"]

    save_snapshot = type(library.adapter).save_snapshot

    def noted_save(self, *args, **options):
        scoped.update(now=options.get("publish_paths") is not None, function=None)
        return save_snapshot(self, *args, **options)

    monkeypatch.setattr(type(library.adapter), "save_snapshot", noted_save)

    def in_steps(run):
        def batches(connection, sql, rows):
            target = re.search(r"insert into library\.(\w+)", sql)
            if name == "discard+keyed":  # the album and credit upserts look their album and artist up by key alone
                sql = KEYED_LOOKUP.sub(r"on bootstrap_context.library_id = \1 + 0", sql)
            steps, start, results = points.get(target.group(1), ()) if target else (), 0, []
            if steps and not may_analyze(connection, target.group(1), rows):
                steps = ()
            for rows_done, names in steps:
                end = len(rows) if rows_done is None else min(rows_done, len(rows))
                if end > start:
                    results += run(connection, sql, rows[start:end]) or []
                    start = end
                    began = time.perf_counter()
                    EXECUTE(connection.cursor(), "discard plans" if name.startswith("discard")
                            else "select library.probe_analyze_bulk_loaded_tables()" if way == "function"
                            else "analyze " + ", ".join(f"library.{table}" for table in names))
                    times.append((target.group(1), end, time.perf_counter() - began))
                    if explains is not None and target.group(1) == "local_albums":
                        lookup_plans(connection, end)
                    if not checked:
                        checked.append(True)
                        locks(connection, names[0])
            if start < len(rows) or not rows:
                results += run(connection, sql, rows[start:]) or []
            return results
        return batches

    checked = []

    def lookup_plans(connection, rows):
        """Why the album loop reads these two tables whole: the planner's two prices for one lookup by key, right now."""
        for table, key in (("local_relation_dirty_albums", "album_id"), ("musicbrainz_artist_attention", "local_artist_id")):
            prices = []
            for sequential in ("on", "off"):
                EXECUTE(connection.cursor(), f"set local enable_seqscan = {sequential}")
                prices.append(EXECUTE(connection.cursor(row_factory=tuple_row), f"""explain select 1 from library.{table}
                    where library_id = (select min(id) from library.libraries) and {key} = 5""").fetchall()[0][0])
            EXECUTE(connection.cursor(), "reset enable_seqscan")
            size = EXECUTE(connection.cursor(row_factory=tuple_row), """select reltuples::bigint, relpages,
                pg_relation_size(oid) / 8192 from pg_class where oid = %s::regclass""", (f"library.{table}",)).fetchone()
            explains.append(f"  PLAN {table} after {rows} albums (planner: rows, pages; real pages {size}): chosen {prices[0]}; "
                            f"without a sequential scan {prices[1]}")

    def locks(connection, table):
        modes = EXECUTE(connection.cursor(row_factory=tuple_row), """select mode from pg_locks where pid = pg_backend_pid()
            and relation = %s::regclass and granted order by 1""", (f"library.{table}",)).fetchall()
        with isolatedPostgres._connect(library.runtime_url) as other:
            EXECUTE(other.cursor(), "set local lock_timeout = '2s'")
            seen = EXECUTE(other.cursor(row_factory=tuple_row), f"select count(*) from library.{table}").fetchone()[0]
            EXECUTE(other.cursor(), f"lock table library.{table} in row exclusive mode nowait")
        out(f"  during the save, after {name} ({table}): locks held {[mode for mode, in modes]}; another connection read "
            f"{seen} rows and took a writer's lock without waiting")

    monkeypatch.setattr(persistence, "_execute_pipeline_batches", in_steps(persistence._execute_pipeline_batches))
    monkeypatch.setattr(persistence, "_execute_set_based_batches", in_steps(persistence._execute_set_based_batches))
    return times


def scan_case(library, monkeypatch, capfd, case, limit_minutes):
    """The app's own first full scan save: `albums` one-track albums of as many artists through save_snapshot, in its one
    connection and transaction, into a library of one album. `none`: never analyzed; `small`: everything analyzed while
    the library had that one album. Option: a trigger group left out, or a cure. `timed` counts nothing."""
    out = Report("rows-first-scan", capfd)
    state, albums, option = case[0], int(case[1]), (case[2] if len(case) > 2 else "base")
    if not begin(library, out, f"first scan {':'.join(case)}", option, limit_minutes):
        return
    try:
        if state == "small":
            isolatedPostgres.settle_maintenance(library.setup_url)
        entries = one_track_albums(library, albums)
        explains = [] if option in ("analyze-wide", "steps", "late", "early") and case[-1] != "timed" else None
        plain = option.removesuffix("-ungranted")
        analyzes = save_with_analyze(library, monkeypatch, out, plain, plain == option, explains) if plain in ANALYZES else []
        if case[-1] == "timed":
            out(f"  STEP save, nothing counted: {saved(library, entries):.2f} s")
        else:
            counted_save(library, monkeypatch, out, entries)
        for line in explains or ():
            out(line)
        if analyzes:
            out(f"  {option}: {len(analyzes)} times, {1000 * sum(spent for *_, spent in analyzes):.0f} ms in all: "
                + ", ".join(f"after {rows} rows of {table} {1000 * spent:.0f} ms" for table, rows, spent in analyzes))
    finally:
        install_cure(library.setup_url, "base")


def rescan_case(library, monkeypatch, capfd, case, limit_minutes):
    """A second full scan save on a new connection: every title changed, then nothing changed. `settled` analyzes the
    library after its first scan, as autovacuum does; `unsettled` rescans before that."""
    out = Report("rows-rescan", capfd)
    option = case[2] if len(case) > 2 else "base"
    first_body = body_of(option) if option in VARIANTS or case[-1] == "whole" else "base"
    if not begin(library, out, f"rescan {':'.join(case)}", first_body, limit_minutes):
        return
    from music_app.services import postgres_connections

    albums, timed = int(case[1]), case[-1] == "timed"
    analyzes = save_with_analyze(library, monkeypatch, out, option) if option in ANALYZES else []
    out(f"  first scan, nothing counted: {saved(library, one_track_albums(library, albums)):.2f} s")
    began = time.perf_counter()
    reconciled(library)
    out(f"  its reconciliation: {time.perf_counter() - began:.2f} s; analyzes so far: {len(analyzes)}")
    install_cure(library.setup_url, body_of(option))
    if case[0] == "settled":
        isolatedPostgres.settle_maintenance(library.setup_url)
    try:
        for title in ("New Title", "Newer Title") if timed else ("New Title",):
            postgres_connections.close_pools()
            entries = one_track_albums(library, albums, title)
            if timed:
                out(f"  STEP save, every title changed, nothing counted: {saved(library, entries):.2f} s")
            else:
                counted_save(library, monkeypatch, out, entries, shown=5)
            reconciled(library)
        out(f"  analyzes in all: {len(analyzes)}")
    finally:
        install_cure(library.setup_url, "base")


def small_change_case(library, monkeypatch, capfd, case, limit_minutes):
    """A save of one changed file and a tag edit beside 1,000 other albums, with the candidate in place and without it:
    the rows both read, and every ANALYZE anything sends."""
    out = Report("rows-small-change", capfd)
    state, option = case
    if not begin(library, out, f"one album: {state}:{option}", option, limit_minutes):
        return
    from music_app.services import postgres_connections

    try:
        edits._seed_albums(library, 1_000, tag="beside", analyse=False)
        if state == "settled":
            isolatedPostgres.settle_maintenance(library.setup_url)
        analyzes = save_with_analyze(library, monkeypatch, out, option) if option in ANALYZES else []
        sent, executed = [], EXECUTE
        edits._hold_background_owners(monkeypatch)

        def noted(self, sql, params=None, **options):
            if isinstance(sql, str) and re.search(r"^\s*analyze\b|probe_analyze", sql, re.IGNORECASE):
                sent.append(sql)
            return executed(self, sql, params, **options)

        changed = {**library.tracks[0], "title": "One Changed Title"}
        library.tracks = [changed, *library.tracks[1:]]
        for what, act in (("save of one changed file", lambda: saved(library, library.tracks, publish_paths={changed["path"]})),
                          ("tag edit", lambda: edits._rename(library, "Renamed Album"))):
            postgres_connections.close_pools()
            read = collections.Counter()

            def counted(self, sql, params=None, **options):
                if not isinstance(sql, str) or uncountable(sql):
                    return noted(self, sql, params, **options)
                before = reads(self.connection)
                result = noted(self, sql, params, **options)
                for name, (seq, idx) in reads(self.connection).items():
                    read[name] += seq + idx - sum(before.get(name, (0, 0)))
                return result

            monkeypatch.setattr(psycopg.Cursor, "execute", counted)
            try:
                act()
            finally:
                monkeypatch.setattr(psycopg.Cursor, "execute", EXECUTE)
            out(f"  {what}: {sum(read.values())} rows read; ANALYZE sent {len(sent)} times, by the candidate {len(analyzes)}; "
                f"{dict(read.most_common(6))}")
            reconciled(library)
        assert not sent and not analyzes, "a small change analyzed"
    finally:
        install_cure(library.setup_url, "base")


def track_copies(connection, albums, count):
    """`count` new tracks, spread over `albums` (ids), in one INSERT; the plan with its times per trigger."""
    columns = edits._catalog_columns(connection, "local_tracks")
    clone = {"track_key": "'copy ' || clock_timestamp()::text || n", "album_id": "(%(albums)s::bigint[])[1 + n % %(size)s]"}
    return [row[0] for row in EXECUTE(psycopg.ClientCursor(connection, row_factory=tuple_row),
        f"""explain (analyze, buffers) insert into library.local_tracks ({", ".join(columns)})
            select {", ".join(clone.get(column, f"source.{column}") for column in columns)}
            from generate_series(1, %(count)s) n,
              lateral (select * from library.local_tracks where id = (select min(id) from library.local_tracks)) source""".replace(
                "n % %(size)s", "n %% %(size)s"),
        {"albums": albums, "size": len(albums), "count": count}).fetchall()]


def album_ids(connection):
    return [row[0] for row in EXECUTE(connection.cursor(row_factory=tuple_row),
                                      "select id from library.local_albums order by id").fetchall()]


def cost_case(library, monkeypatch, capfd, limit_minutes):
    """What each cure costs on a settled library of 101 albums: 10,000 tracks inserted by one statement (the marking
    function runs once per track), and a save of one changed track, timed without counting."""
    out = Report("rows-cost", capfd)
    if not begin(library, out, "cost per call", "base", limit_minutes):
        return
    edits._seed_albums(library, 100, tag="cost")
    isolatedPostgres.settle_maintenance(library.setup_url)
    changes = 0
    try:
        for name in ("base", "setting", "keyed", "keyed+setting", "keyed+noseq", "base"):
            install_cure(library.setup_url, name)
            times = collections.defaultdict(list)
            for _ in range(5):
                with isolatedPostgres._connect(library.setup_url) as connection:
                    for line in track_copies(connection, album_ids(connection), 10_000):
                        if found := re.search(r"(Execution Time|Trigger local_tracks_\w+): (?:time=)?([\d.]+)", line):
                            times[found.group(1)].append(float(found.group(2)))
                    connection.rollback()
            single = []
            for _ in range(25):
                changes += 1
                changed = {**library.tracks[0], "title": f"Change {changes}"}
                single.append(1000 * saved(library, [changed, *library.tracks[1:]], publish_paths={changed["path"]}))
                reconciled(library)
            out(f"  {name}: 10,000 tracks, median of 5, ms: "
                + ", ".join(f"{key.removeprefix('Trigger local_tracks_')} {statistics.median(values):.0f} "
                            f"({min(values):.0f}-{max(values):.0f})" for key, values in times.items())
                + f"; one-album save, median of 25, ms: {statistics.median(single):.1f} ({min(single):.1f}-{max(single):.1f})")
    finally:
        install_cure(library.setup_url, "base")


def old_connection_case(library, monkeypatch, capfd, limit_minutes):
    """A connection that used the triggers while the library had one album, after the library grew to 1,000."""
    out = Report("rows-old-connection", capfd)
    if not begin(library, out, "old connection", "base", limit_minutes):
        return
    isolatedPostgres.settle_maintenance(library.setup_url)
    with isolatedPostgres._connect(library.setup_url) as old:
        for _ in range(12):
            track_copies(old, album_ids(old), 1)
        old.rollback()
        edits._seed_albums(library, 1_000, tag="grown", analyse=False)
        for when in ("before the grown tables are analyzed", "after it"):
            if when == "after it":
                isolatedPostgres.settle_maintenance(library.setup_url)
            with isolatedPostgres._connect(library.setup_url) as new:
                for name, connection in (("old connection", old), ("new connection", new)):
                    ids = album_ids(connection)
                    before = reads(connection)
                    for number in range(20):
                        track_copies(connection, [ids[-1 - number]], 1)
                    after = reads(connection)
                    connection.rollback()
                    delta = {table: (seq - before.get(table, (0, 0))[0], idx - before.get(table, (0, 0))[1])
                             for table, (seq, idx) in after.items()}
                    out(f"  {name}, {when}: 20 single-track inserts read (seq, index) "
                        + ", ".join(f"{table} {counts}" for table, counts in sorted(delta.items()) if any(counts)))


@pytest.mark.parametrize("case", CASES, ids=[":".join(case) for case in CASES])
def test_replay(library, monkeypatch, capfd, case):
    with plain_failure():
        replay_case(library, monkeypatch, capfd, case, LIMIT_MINUTES)
