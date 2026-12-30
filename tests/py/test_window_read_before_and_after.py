"""Test-only measurement, never merged: how long Album Details takes to answer on the released code, on the code before
its cures and on this one, in turns on one machine. Every turn is a process of its own, from its own code and migrations,
on a database built anew, with the albums' stored duplicate results, as a serving library has them. Cold: the first
answer on new database connections. Warm: the answers that follow on the same ones. The first turn of each side also
says which functions take the time, and what each part of the two large statements costs to plan. Nothing is judged."""
import cProfile
import hashlib
import json
import os
import pstats
import re
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from functools import partial
from itertools import permutations
from pathlib import Path

from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401

RELEASED = "3d3d92ce1ad25a30934776dc7482217a9cc78a5a"
BEFORE = "d1a21834661d0634f45a20aa560456f834a5ca2c"
OUT, DEEP = "WINDOW_READ_OUT", "WINDOW_READ_DEEP"
NOW = datetime(2026, 12, 30, tzinfo=timezone.utc)
SIZES = {"12 songs": 12, "150 songs": 150}
# What the album is in this code; the released code knows no release, so all three are the same to it.
KINDS = {"no release": "Plain", "release, nothing to change": "Harbour", "release, every song's artist waits": "Lantern"}
ORDERS = (*permutations(("released", "before", "now")), *permutations(("now", "released", "before")))[:10]
CONNECTING = "[a new connection, no statement]"
COLD, WARM, WARMED, PROFILED, PLANNED = 5, 15, 3, 30, 5


def test_the_windows_reads_before_and_after(tmp_path):
    root = Path(__file__).parents[2]
    places = {"now": root}
    for side, commit in (("released", RELEASED), ("before", BEFORE)):
        places[side] = tmp_path / side
        for step in (["init", "-q", str(places[side])],
                     ["-C", str(places[side]), "fetch", "-q", "--depth", "1",
                      "https://github.com/idanilovqa/AlbumHaven", commit],
                     ["-C", str(places[side]), "-c", "core.longpaths=true", "checkout", "-q", "--detach", commit]):
            subprocess.run(["git", *step], check=True, timeout=600)
        (places[side] / "tests" / "py" / Path(__file__).name).write_bytes(Path(__file__).read_bytes())
    found = {"released": [], "before": [], "now": []}
    for turn, side in enumerate(side for order in ORDERS for side in order):
        out, begun = tmp_path / f"{turn}.json", time.monotonic()
        run = subprocess.run(
            [sys.executable, "-m", "pytest", f"tests/py/{Path(__file__).name}::test_one_turn", "-q", "-x",
             f"--basetemp={tmp_path / f'run{turn}'}"],
            cwd=places[side], env={**os.environ, OUT: str(out), **({} if found[side] else {DEEP: "1"})}, timeout=1500,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        assert run.returncode == 0, f"{side}, turn {turn}:\n{run.stdout[-9000:]}"
        found[side].append(json.loads(out.read_text(encoding="utf-8")))
        for line in found[side][-1].pop("lines"):
            _say(f"{side} | {line}")
        _say(f"TURN {turn} {side}: {time.monotonic() - begun:.0f} s")

    def middle(turn, case, key="ms"):
        return statistics.median(one[key] for one in turn[case])

    for case in found["now"][0]:
        for side, turns in found.items():
            if case in turns[0]:
                _say(f"MEASURE {case} | {side}: {statistics.median(middle(turn, case) for turn in turns):.1f} ms,"
                     f" {statistics.median(middle(turn, case, 'sql_ms') for turn in turns):.1f} ms of it in statements,"
                     f" {sorted({one['statements'] for turn in turns for one in turn[case]})} statements,"
                     f" {sorted({one['size'] for turn in turns for one in turn[case]})} bytes")
        for old_side, new_side in (("released", "before"), ("released", "now"), ("before", "now")):
            pairs = [(middle(old, case), middle(new, case)) for old, new in zip(found[old_side], found[new_side])]
            _say(f"ROUNDS {case} | {old_side} to {new_side} | faster in {sum(new < old for old, new in pairs)} of"
                 f" {len(pairs)} | {', '.join(f'{old:.1f}->{new:.1f}' for old, new in pairs)}"
                 f" | median difference {statistics.median(new - old for old, new in pairs):+.1f} ms")
        for side, turns in found.items():
            texts = {}
            for one in (one for turn in turns for one in turn[case]):
                for text, (ms, times) in one["texts"].items():
                    texts.setdefault(text, []).append((ms, times))
            asked = sum(len(turn[case]) for turn in turns)
            for text, seen in sorted(texts.items(), key=lambda item: -sum(ms for ms, _times in item[1]))[:12]:
                _say(f"STATEMENT {case} | {side} | {sum(ms for ms, _times in seen) / asked:.2f} ms,"
                     f" median {statistics.median(ms for ms, _times in seen):.2f} | {sum(times for _ms, times in seen) / asked:.1f}x"
                     f" | {text}")


def _say(line):
    path = Path(__file__).parents[2] / "test-results" / "regression-gates" / "focused" / "window-read.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as report:
        report.write(line + "\n")
    print(line, file=sys.__stdout__, flush=True)


def test_one_turn(watcher_repair_inventory, tmp_path, monkeypatch):  # noqa: F811
    import config as app_config
    import psycopg

    from music_app.services import library_browse_postgres as browse
    from music_app.services import postgres_connections, problematic_index
    from tests.e2e.support import isolatedPostgres
    from tests.py.asgi_testing import create_test_asgi_app, decode_json, run_asgi_request

    try:
        from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
    except ImportError:  # the released code
        MusicBrainzCorrectionsPostgresRepository = None

    # A serving library reads its albums' stored duplicate results; the tests' own setting leaves them out.
    monkeypatch.setenv(problematic_index.ENABLED_KEY, "1")
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda _repository: None)
    fixture, songs = watcher_repair_inventory, []

    def album(title, count):
        for number in range(1, count + 1):
            entry = fixture.entry(f"Band {title}/{title}/{number:03}.flac", artist=f"Band {title}", album=title)
            entry.update(album_artist=f"Band {title}", artists=[f"Band {title}"], title=f"Song {number}", track_number=number)
            songs.append(entry)

    for count in SIZES.values():
        for name in KINDS.values():
            album(f"{name} {count}", count)
    for index in range(300):
        album(f"Other {index}", 10)
    fixture.seed(*songs)
    setup = isolatedPostgres._connect(fixture.setup_url)
    if MusicBrainzCorrectionsPostgresRepository is not None:
        for number, (name, count) in enumerate((name, count) for name in ("Harbour", "Lantern") for count in SIZES.values()):
            _match(setup, f"{name} {count}", "Robin Example" if name == "Lantern" else f"Band {name} {count}", number, count)
        setup.commit()
        MusicBrainzCorrectionsPostgresRepository(fixture.config).refresh()
    keys = {row["title"]: row["album_key"] for row in setup.execute("select title, album_key from library.local_albums")}
    if MusicBrainzCorrectionsPostgresRepository is not None:
        waiting = setup.execute("select count(*) as n from library.local_album_musicbrainz_correction_rows"
                                " where album_key = %s", (keys["Lantern 150"],)).fetchone()["n"]
        assert waiting >= 150, "every song's artist waits"
    setup.commit()
    problematic_index.prepare_for_serving(browse.PostgresLibraryBrowseRepository(fixture.config))
    setup.autocommit = True
    setup.execute("analyze")

    monkeypatch.setenv("ALBUM_HAVEN_APP_DATABASE_URL", fixture.runtime_url)
    monkeypatch.setattr(app_config.Config, "ALBUM_HAVEN_APP_DATABASE_URL", fixture.runtime_url)
    app = create_test_asgi_app(tmp_path / "window-read-app", monkeypatch)
    app.state.config["ALBUM_HAVEN_APP_DATABASE_URL"] = fixture.runtime_url
    app.state.config[problematic_index.ENABLED_KEY] = "1"

    texts, busy, asked = {}, [], {}
    for name in ("execute", "executemany"):
        def timed(self, *args, _run=getattr(psycopg.Cursor, name), **kwargs):
            begun = time.perf_counter()
            try:
                return _run(self, *args, **kwargs)
            finally:
                query = args[0] if args else kwargs["query"]
                text = query if isinstance(query, str) else query.decode() if isinstance(query, bytes) else repr(query)
                asked[text] = args[1] if len(args) > 1 else None
                known = texts.setdefault(text, [0.0, 0])
                known[0] += 1000 * (time.perf_counter() - begun)
                known[1] += 1
        monkeypatch.setattr(psycopg.Cursor, name, timed)

    connect = psycopg.Connection.connect.__func__

    def connected(cls, *args, **kwargs):
        begun = time.perf_counter()
        try:
            return connect(cls, *args, **kwargs)
        finally:
            known = texts.setdefault(CONNECTING, [0.0, 0])
            known[0] += 1000 * (time.perf_counter() - begun)
            known[1] += 1
    monkeypatch.setattr(psycopg.Connection, "connect", classmethod(connected))

    results = {"lines": []}

    def measured(case, work):
        texts.clear()
        begun = time.perf_counter()
        size = work()
        taken = 1000 * (time.perf_counter() - begun)
        named = {}
        for text, (ms, times) in list(texts.items()):
            short = " ".join(text.split())
            short = f"{hashlib.sha256(short.encode()).hexdigest()[:6]} {short[:170]} … {short[-70:]}"
            named[short] = [ms, times]
        results.setdefault(case, []).append({
            "ms": taken, "sql_ms": sum(ms for text, (ms, _times) in named.items() if CONNECTING not in text), "size": size,
            "statements": sum(times for _ms, times in named.values()), "texts": named})

    def opened(title):
        def work():
            status, _headers, body = run_asgi_request(app, "GET", "/album-details", query={"album_key": keys[title]})
            assert status == 200, body
            busy[:] = [body]
            return len(body)
        return work

    opened("Other 0")()  # What the process sets up once is no part of any case.
    for size, count in SIZES.items():
        for kind, name in KINDS.items():
            title = f"{name} {count}"
            for _again in range(COLD):
                postgres_connections.close_pools()
                measured(f"{size}, {kind}: cold", opened(title))
            for _again in range(WARM):
                measured(f"{size}, {kind}: warm", opened(title))
            assert len(decode_json(busy[0])["album"]["tracks"]) == count, title

    # The machine alone: a statement and a loop that are the same in both versions.
    for _again in range(WARM):
        measured("control: one fixed statement", lambda: setup.execute(
            "select sum(hashtext(n::text)::bigint) as n from generate_series(1, 60000) n").fetchone() and 0)
        measured("control: one fixed loop", lambda: len(json.dumps([{"n": n, "text": str(n)} for n in range(20000)])))

    # A serving app plans its first statements on a connection before a user waits for it: the first opening there.
    from music_app.services.postgres_first_requests import first_request_warmers

    for title in ("Plain 12", "Lantern 12", "Plain 150", "Lantern 150"):
        for _again in range(WARMED):
            postgres_connections.close_pools()
            postgres_connections.prewarm_connection_pool(fixture.runtime_url, warmers=first_request_warmers(fixture.config))
            measured(f"{title}: first on connections the app warmed", opened(title))
    postgres_connections.close_pools()

    # What the first opening costs while the stored results are not there yet: the copies are looked for.
    app.state.config[problematic_index.ENABLED_KEY] = "0"
    for _again in range(COLD):
        postgres_connections.close_pools()
        measured("150 songs, release, every song's artist waits, no stored duplicates: cold", opened("Lantern 150"))
    app.state.config[problematic_index.ENABLED_KEY] = "1"

    if DEEP in os.environ:
        for title in ("Plain 150", "Harbour 150", "Lantern 150"):
            results["lines"] += _profiled(title, opened(title), monkeypatch)
        for title in ("Plain 150", "Lantern 12", "Lantern 150"):
            asked.clear()
            opened(title)()
            results["lines"] += _planned(title, dict(asked), fixture.runtime_url, monkeypatch)

    setup.close()
    isolatedPostgres.quiesce_background_executors()
    postgres_connections.close_pools()
    Path(os.environ[OUT]).write_text(json.dumps(results), encoding="utf-8")


def _profiled(title, work, monkeypatch):
    """Per opening, each function's own time and its time with what it calls, on the worker that answers: from the
    album's read to the finished answer."""
    from music_app.routes import api_read_asgi_routes as routes

    profile, rows = cProfile.Profile(), []
    build = routes.PostgresLibraryBrowseRepository.build_album_detail_payload
    answer = routes._album_details_response

    def started(*args, **kwargs):
        profile.enable()
        return build(*args, **kwargs)

    def finished(*args, **kwargs):
        try:
            return answer(*args, **kwargs)
        finally:
            profile.disable()

    with monkeypatch.context() as patch:
        patch.setattr(routes.PostgresLibraryBrowseRepository, "build_album_detail_payload", started)
        patch.setattr(routes, "_album_details_response", finished)
        for _again in range(PROFILED):
            work()
    for (path, _line, function), (_primitive, calls, own, whole, _callers) in pstats.Stats(profile).stats.items():
        place = path.replace("\\", "/")
        place = place[place.index("music_app/"):] if "music_app/" in place else place.rsplit("/", 1)[-1]
        rows.append((1000 * own / PROFILED, 1000 * whole / PROFILED, calls / PROFILED, f"{place} {function}"))
    yield f"PROFILE {title} | all of it {sum(row[0] for row in rows):.1f} ms"
    chosen = {*sorted(rows, reverse=True)[:60],
              *sorted((row for row in rows if "music_app/" in row[3]), key=lambda row: -row[1])[:140]}
    for own, whole, calls, function in sorted(chosen, key=lambda row: -row[1]):
        yield f"PROFILE {title} | own {own:.2f} | whole {whole:.2f} | {calls:.0f}x | {function}"


def _planned(title, asked, url, monkeypatch):
    """The page's two large statements on new connections, in the page's order: planning and execution apart, the first
    time a connection plans each and again; then the same with one part taken out, which is what that part costs."""
    from music_app.services import library_browse_postgres as browse
    from tests.e2e.support import isolatedPostgres

    def explained(connection, text, params):
        with connection.transaction():
            connection.execute("set local plan_cache_mode = force_generic_plan")
            begun = time.perf_counter()
            (document,), = connection.execute("explain (analyze, format json) " + text, params).fetchone().values()
            document["All of it"] = 1000 * (time.perf_counter() - begun)
        return document

    def times(name, statements):
        seen = {}
        for _again in range(PLANNED):
            connection = isolatedPostgres._connect(url)
            connection.autocommit = True
            for pass_name in ("new connection", "again"):
                for kind, (text, params) in statements.items():
                    document = explained(connection, text, params)
                    seen.setdefault((kind, pass_name), []).append(document)
            connection.close()
        for (kind, pass_name), documents in seen.items():
            yield (f"PLAN {title} | {kind} | {name} | {pass_name} | plan"
                   f" {statistics.median(one['Planning Time'] for one in documents):.1f} ms, run"
                   f" {statistics.median(one['Execution Time'] for one in documents):.1f} ms, with parsing"
                   f" {statistics.median(one['All of it'] for one in documents):.1f} ms")
        if name == "whole":
            for (kind, pass_name), documents in seen.items():
                if pass_name == "again":
                    yield from (f"NODE {title} | {kind} | {line}" for line in _slowest(documents[-1]))

    rows = next(((text, params) for text, params in asked.items() if "legacy_scrobble_counts as (" in text), None)
    detail = next(((text, params) for text, params in asked.items() if "credit_galleries" in text), None)
    yield from times("whole", {kind: one for kind, one in (("rows", rows), ("detail", detail)) if one})
    if detail is None or title != "Lantern 150":
        return

    def rebuilt(kind):
        """The statement as the code writes it now, with whatever is patched."""
        kept = []

        class Recorder:
            def execute(self, text, params=None, **_options):
                kept.append((text, params))
                return self

            def fetchall(self):
                return []

        if kind == "rows":
            browse.PostgresLibraryBrowseRepository(
                {"ALBUM_HAVEN_APP_DATABASE_URL": url})._load_album_detail_rows(rows[1]["album_key"], connection=Recorder())
        else:
            browse._album_musicbrainz_detail(Recorder(), detail[1]["album_id"], credit_keys=detail[1]["credit_keys"])
        return next(one for one in kept if one[1])

    from music_app.services import musicbrainz_corrections_postgres as corrections

    none, facts = "null::jsonb", {"split", "collaboration", "discogs"}
    columns, joins = browse._artist_musicbrainz_projection_columns_sql, browse._artist_musicbrainz_projection_joins_sql

    def without(taken):
        kept = frozenset(facts - taken)
        return {"_artist_musicbrainz_projection_columns_sql": partial(columns, facts=kept),
                "_artist_musicbrainz_projection_joins_sql": partial(joins, facts=kept)}

    pages = browse._ALBUM_PAGES_COLUMN
    sets = re.compile(r"cross join lateral \(\s+select coalesce\(jsonb_agg\(jsonb_build_object\(\s+'path', files\.private_path,"
                      r" 'outcome'.*?\n      \) leftovers", re.S)
    joined = re.compile(r"cross join lateral \(\s+select coalesce\(jsonb_agg\(jsonb_build_object\(\s+'path', files\.private_path,"
                        r" 'join_id'.*?\n      \) joined\)", re.S)
    no_sets, one = sets.subn("cross join (select '[]'::jsonb as rows) leftovers", pages)
    no_joined, two = joined.subn("cross join (select '[]'::jsonb as rows) joined)", pages)
    assert (one, two) == (1, 1), "the pages column reads as it did"
    parts = {
        "rows": {
            "without the album's genres": {"_album_genre_sql": lambda *_a, **_k: "null::text[] as album_genres"},
            "without the split names": without({"split"}),
            "without the collaboration": without({"collaboration"}),
            "without the Discogs identity": without({"discogs"}),
            "without the three artist facts": without(facts),
            "without the artist facts and genres": {
                **without(facts), "_album_genre_sql": lambda *_a, **_k: "null::text[] as album_genres"}},
        "detail": {
            **{f"without {name.removeprefix('_ALBUM_').removesuffix('_COLUMN').lower()}": {name: none} for name in (
                "_ALBUM_ARTIST_COLUMN", "_ALBUM_RELEASE_COLUMN", "_ALBUM_PAGES_COLUMN", "_ALBUM_SERIES_COLUMN",
                "_ALBUM_CREDIT_GALLERIES_COLUMN", "_ALBUM_DISCOGS_COLUMN")},
            "without the song sets of the pages": {"_ALBUM_PAGES_COLUMN": no_sets},
            "without the joined songs of the pages": {"_ALBUM_PAGES_COLUMN": no_joined},
            "without the split names": {"_split_album_groups_cte_sql": lambda *_a, **_k: (
                "split_album_groups as (select null::bigint as album_id, null::text as group_label)")},
            "without shown": {}},
    }
    for kind, taken in parts.items():
        for name, patched in taken.items():
            with monkeypatch.context() as patch:
                for attribute, value in patched.items():
                    patch.setattr(browse, attribute, value)
                if name == "without shown":
                    patch.setattr(corrections, "shown_rows_column_sql", lambda *_a: none)
                statement = rebuilt(kind)
            yield from times(name, {kind: statement})


def _slowest(document):
    """The ten nodes of a plan that took longest themselves."""
    def nodes(node):
        yield node
        for child in node.get("Plans", ()):
            yield from nodes(child)

    def spent(node):
        return node["Actual Total Time"] * node["Actual Loops"]

    every = [(spent(node) - sum(map(spent, node.get("Plans", ()))), node) for node in nodes(document["Plan"])]
    for own, node in sorted(every, key=lambda one: -one[0])[:10]:
        yield (f"{own:.2f} ms | {node['Node Type']} {node.get('Relation Name', '')} {node.get('Index Name', '')}"
               f" {node.get('CTE Name', '')} {node.get('Function Name', '')} | {node.get('Subplan Name', '')}"
               f" | {node['Actual Rows']} rows {node['Actual Loops']}x | removed {node.get('Rows Removed by Filter', 0)}"
               f" | {str(node.get('Filter', ''))[:120]}")


def _match(setup, title, credit, number, count):
    """The album's release as a lookup stores it, every song credited to ``credit``."""
    group, release = (f"00000000-0000-4000-8000-000000{kind}{number:04}" for kind in ("0a", "0b"))
    parts = [{"name": credit, "artist_name": credit}]
    media = [{"position": 1, "tracks": [{"position": n, "title": f"Song {n}", "artist_credit": parts}
                                        for n in range(1, count + 1)]}]
    setup.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at) values (%s, %s, %s)",
                  (group, title, NOW))
    setup.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media,"
                  " refreshed_at) values (%s, %s, %s, %s::jsonb, %s::jsonb, %s)",
                  (release, group, title, json.dumps(parts), json.dumps(media), NOW))
    setup.execute("insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
                  " release_mbid, decision_source, matcher_version, observed_at, match_quality) select library_id,"
                  " album_key, 'release', %s, %s, 'automatic', 1, %s, 'order_exact' from library.local_albums"
                  " where title = %s", (group, release, NOW, title))


# One of the two in each process, so that neither is skipped.
if OUT in os.environ:
    del test_the_windows_reads_before_and_after
else:
    del test_one_turn
