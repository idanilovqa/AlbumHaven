"""Test-only measurement, never merged: how long Album Details takes to answer on the released code and on this one, in
turns on one machine. Every turn is a process of its own, from its own code and migrations, on a database built anew.
Cold: the first answer on new database connections. Warm: the answers that follow on the same ones. The MusicBrainz Info
window is in this code alone, so its read is measured with and without the release's credit. Nothing is judged."""
import hashlib
import json
import os
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401

RELEASED = "3d3d92ce1ad25a30934776dc7482217a9cc78a5a"
OUT = "WINDOW_READ_OUT"
NOW = datetime(2026, 12, 30, tzinfo=timezone.utc)
SIZES = {"12 songs": 12, "150 songs": 150}
# What the album is in this code; the released code knows no release, so all three are the same to it.
KINDS = {"no release": "Plain", "release, nothing to change": "Harbour", "release, every song's artist waits": "Lantern"}
ORDERS = (("released", "now"), ("now", "released")) * 5
COLD, WARM = 5, 15


def test_the_windows_reads_before_and_after(tmp_path):
    root = Path(__file__).parents[2]
    places = {"now": root, "released": tmp_path / "released"}
    for step in (["init", "-q", str(places["released"])],
                 ["-C", str(places["released"]), "fetch", "-q", "--depth", "1",
                  "https://github.com/idanilovqa/AlbumHaven", RELEASED],
                 ["-C", str(places["released"]), "-c", "core.longpaths=true", "checkout", "-q", "--detach", RELEASED]):
        subprocess.run(["git", *step], check=True, timeout=600)
    (places["released"] / "tests" / "py" / Path(__file__).name).write_bytes(Path(__file__).read_bytes())
    found = {"released": [], "now": []}
    for turn, side in enumerate(side for order in ORDERS for side in order):
        out, begun = tmp_path / f"{turn}.json", time.monotonic()
        run = subprocess.run(
            [sys.executable, "-m", "pytest", f"tests/py/{Path(__file__).name}::test_one_turn", "-q", "-x",
             f"--basetemp={tmp_path / f'run{turn}'}"],
            cwd=places[side], env={**os.environ, OUT: str(out)}, timeout=1500,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        assert run.returncode == 0, f"{side}, turn {turn}:\n{run.stdout[-9000:]}"
        found[side].append(json.loads(out.read_text(encoding="utf-8")))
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
        if case not in found["released"][0]:
            continue
        pairs = [(middle(old, case), middle(new, case)) for old, new in zip(found["released"], found["now"])]
        _say(f"ROUNDS {case} | now faster in {sum(new < old for old, new in pairs)} of {len(pairs)}"
             f" | {', '.join(f'{old:.1f}->{new:.1f}' for old, new in pairs)}"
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

    from music_app.services import postgres_connections
    from tests.e2e.support import isolatedPostgres
    from tests.py.asgi_testing import create_test_asgi_app, decode_json, run_asgi_request

    try:
        from music_app.services import musicbrainz_album_info_postgres as info
        from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
    except ImportError:  # the released code
        info = None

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
    if info is not None:
        for number, (name, count) in enumerate((name, count) for name in ("Harbour", "Lantern") for count in SIZES.values()):
            _match(setup, f"{name} {count}", "Robin Example" if name == "Lantern" else f"Band {name} {count}", number, count)
        setup.commit()
        MusicBrainzCorrectionsPostgresRepository(fixture.config).refresh()
    keys = {row["title"]: row["album_key"] for row in setup.execute("select title, album_key from library.local_albums")}
    account = setup.execute("select account_id from app.bootstrap_owners where owner_key = 'local-bootstrap-owner'"
                            ).fetchone()["account_id"]
    if info is not None:
        waiting = setup.execute("select count(*) as n from library.local_album_musicbrainz_correction_rows"
                                " where album_key = %s", (keys["Lantern 150"],)).fetchone()["n"]
        assert waiting >= 150, "every song's artist waits"
    setup.commit()
    setup.autocommit = True
    setup.execute("analyze")

    monkeypatch.setenv("ALBUM_HAVEN_APP_DATABASE_URL", fixture.runtime_url)
    monkeypatch.setattr(app_config.Config, "ALBUM_HAVEN_APP_DATABASE_URL", fixture.runtime_url)
    app = create_test_asgi_app(tmp_path / "window-read-app", monkeypatch)
    app.state.config["ALBUM_HAVEN_APP_DATABASE_URL"] = fixture.runtime_url

    texts, busy = {}, []
    for name in ("execute", "executemany"):
        def timed(self, *args, _run=getattr(psycopg.Cursor, name), **kwargs):
            begun = time.perf_counter()
            try:
                return _run(self, *args, **kwargs)
            finally:
                query = args[0] if args else kwargs["query"]
                text = query if isinstance(query, str) else query.decode() if isinstance(query, bytes) else repr(query)
                known = texts.setdefault(text, [0.0, 0])
                known[0] += 1000 * (time.perf_counter() - begun)
                known[1] += 1
        monkeypatch.setattr(psycopg.Cursor, name, timed)

    results = {}

    def measured(case, work):
        texts.clear()
        begun = time.perf_counter()
        size = work()
        taken = 1000 * (time.perf_counter() - begun)
        named = {}
        for text, (ms, times) in texts.items():
            short = " ".join(text.split())
            short = f"{hashlib.sha256(short.encode()).hexdigest()[:6]} {short[:170]} … {short[-70:]}"
            named[short] = [ms, times]
        results.setdefault(case, []).append({
            "ms": taken, "sql_ms": sum(ms for ms, _times in named.values()), "size": size,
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

    if info is not None:
        whole = info._READ_SQL
        without = whole.replace("editions.artist_credit as release_credit", "null::jsonb as release_credit")
        assert without != whole
        repository = info.MusicBrainzAlbumInfoPostgresRepository(fixture.config)
        for size, count in SIZES.items():
            key = keys[f"Lantern {count}"]

            def read():
                answer = repository.read(album_key=key, actor_account_id=account)
                assert answer["release"], "the album has a release"
                return 0

            for warmth, times in (("cold", COLD), ("warm", WARM)):
                for again in range(times):
                    for name, sql in (("with", whole), ("without", without))[::1 if again % 2 else -1]:
                        monkeypatch.setattr(info, "_READ_SQL", sql)
                        if warmth == "cold":
                            postgres_connections.close_pools()
                        measured(f"MusicBrainz Info, {size}, {name} the release's credit: {warmth}", read)

    setup.close()
    isolatedPostgres.quiesce_background_executors()
    postgres_connections.close_pools()
    Path(os.environ[OUT]).write_text(json.dumps(results), encoding="utf-8")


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
