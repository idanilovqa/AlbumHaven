"""Measurement branch only, never for main. The published library of test_library_route_scanned_rows_postgres.py: rows
read per statement while its rows are cloned, published and evaluated for Problematic Files, at two sizes and more.

Case: state:tracks. `none` never analyzes, `analyzed` analyzes right after the rows go in (both with autovacuum off),
`untouched` is the fixture as it is, with the server's own autovacuum."""
import collections
import threading
import time

import psycopg
import pytest
from psycopg.rows import tuple_row

from tests.e2e.support import isolatedPostgres
from tests.py import test_library_route_scanned_rows_postgres as routes
from tests.py.rows_probe_support import Report, believes, countable, plain_failure, set_autovacuum, spent_minutes, uncountable
from tests.py.test_library_route_scanned_rows_postgres import published_library  # noqa: F401

CASES = [tuple(case.split(":")) for case in """
none:10000 none:40000 analyzed:10000 analyzed:40000 untouched:160000 untouched:10000 untouched:40000
""".split()]
LIMIT_MINUTES = 110
INVENTORY = ("local_artists", "local_albums", "local_tracks", "local_track_files", "local_album_featured_artists")
EXECUTE = psycopg.Cursor.execute
READS = """select relname, coalesce(seq_tup_read,0) + coalesce(idx_tup_fetch,0) from pg_stat_xact_user_tables
           where schemaname in ('library','app') and coalesce(seq_tup_read,0) + coalesce(idx_tup_fetch,0) > 0"""


def reads(connection):
    if not countable(connection):
        return {}
    return dict(EXECUTE(connection.cursor(row_factory=tuple_row), READS).fetchall())


def publication_case(published_library, monkeypatch, capfd, case, limit_minutes):
    out = Report("rows-publication", capfd)
    out(f"\n######## {':'.join(case)} after {spent_minutes():.1f} min")
    if spent_minutes() > limit_minutes:
        out("  NOT MEASURED: no time left")
        return
    setup_url = isolatedPostgres.resolve_isolated_database_urls()[0]
    from music_app.services import library_browse_postgres as browse, problematic_index

    state, tracks = case[0], int(case[1])
    step = {"name": "template"}
    totals = collections.defaultdict(lambda: [0, 0.0, 0, collections.Counter(), 0])
    marks = [("start", time.perf_counter())]
    lock = threading.Lock()

    def mark(name, following):
        marks.append((name, time.perf_counter()))
        step["name"] = following

    def measured(self, sql, params=None, **options):
        if not isinstance(sql, str) or step["name"] == "template" or uncountable(sql):
            return EXECUTE(self, sql, params, **options)
        connection, name = self.connection, step["name"]
        before, began = reads(connection), time.perf_counter()
        result = EXECUTE(self, sql, params, **options)
        took, after = time.perf_counter() - began, reads(connection)
        with lock:
            record = totals[(name, threading.current_thread().name.split("_")[0], " ".join(sql.split()))]
            record[0] += 1
            record[1] += took
            record[2] += max(self.rowcount, 0)
            # Outside a transaction the server may report and clear its counters in between: then too few are seen.
            record[4] += connection.info.transaction_status == 0 and any(after.get(t, 0) < n for t, n in before.items())
            for table, n in after.items():
                if n > before.get(table, 0):
                    record[3][table] += n - before.get(table, 0)
        return result

    clone, reconcile = routes._clone_first_album_rows, routes._finish_live_reconciliation

    def cloning(connection, albums, **options):
        set_autovacuum(connection, state == "untouched")
        mark("template library", "clone")
        clone(connection, albums, **options)

    def reconciling(config):
        mark("clone", "publication")
        if state == "analyzed":
            step["name"] = "template"
            with isolatedPostgres._connect(setup_url) as connection:
                connection.autocommit = True
                connection.execute("vacuum (analyze)")
            mark("vacuum analyze", "publication")
        out("  planner believes: " + believes(setup_url, INVENTORY))
        reconcile(config)
        mark("publication", "after")

    monkeypatch.setattr(routes, "_clone_first_album_rows", cloning)
    monkeypatch.setattr(routes, "_finish_live_reconciliation", reconciling)
    monkeypatch.setattr(psycopg.Cursor, "execute", measured)
    if state == "none":  # the fixture vacuums and analyzes everything at its end; the pass is measured without that
        monkeypatch.setattr(isolatedPostgres, "settle_maintenance", lambda _url: None)
    failure = None
    try:
        app = published_library(albums=tracks // 16, tracks_per_album=16)
        mark("loose tracks and maintenance", "problematic pass")
        out("  before the pass: " + believes(setup_url, INVENTORY))
        repository = browse.PostgresLibraryBrowseRepository(app.state.config, connect=isolatedPostgres._connect)
        problematic_index.wait_for_background_work()
        problematic_index.prepare_for_serving(repository)
        mark("problematic pass", "template")
    except Exception as error:  # its counts so far are printed first
        failure = error
        out(f"  STOPPED in step {step['name']}: {type(error).__name__}")
        mark("stopped", "template")

    last = marks[0][1]
    for name, at in marks[1:]:
        out(f"  STEP {name}: {at - last:.2f} s")
        last = at
    for name in ("clone", "publication", "after", "problematic pass"):
        rows = [(key, value) for key, value in totals.items() if key[0] == name]
        out(f"  == {name}: {sum(sum(v[3].values()) for _, v in rows)} rows read, {sum(v[1] for _, v in rows):.2f} s in SQL")
        chosen = {key for key, _ in sorted(rows, key=lambda r: -sum(r[1][3].values()))[:6]}
        chosen |= {key for key, _ in sorted(rows, key=lambda r: -r[1][1])[:4]}
        for key, (calls, took, returned, read, blind) in sorted(rows, key=lambda r: -sum(r[1][3].values())):
            if key in chosen:
                out(f"    {sum(read.values()):>10} rows read, {returned} returned, {calls} calls ({blind} undercounted), {took:.2f} s, "
                    f"{key[1]}: {key[2][:80]} ... {key[2][-90:]}")
                out(f"               {dict(read.most_common(4))}")
    if failure:
        raise failure


@pytest.mark.parametrize("case", CASES, ids=[":".join(case) for case in CASES])
def test_publication(published_library, monkeypatch, capfd, case):
    with plain_failure():
        publication_case(published_library, monkeypatch, capfd, case, LIMIT_MINUTES)
