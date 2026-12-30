"""Measurement of a throwaway branch: an ordinary save, a new title and a split, before and after two changes, in turns on one machine.

The library is the one the cold-start target runs on (run with --targets cold-start, which downloads it).
It starts a PostgreSQL server of its own beside the job's (loopback, trust, port 56611) with fresh copies of the library for each tree, and
runs zz_replay_shares_probe.py in each tree. The result is printed and kept in the job's artifact."""
import hashlib, json, os, platform, re, statistics, subprocess, sys, time
from collections import defaultdict
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
TREES = {}
JOINS = {"without": "a17bd7930a6c0003acaa5f2998d15bcf99095c5b", "with": ""}  # Without 0982, and with it (this commit).
SHAPES = ("one shape", "spread titles")
PORT, ROUNDS = 56611, 3
OUT = REPO / "test-results/regression-gates/replay-shares"


@pytest.mark.skipif(os.environ.get("GITHUB_ACTIONS") != "true", reason="a measurement for a hosted runner")
def test_shares_of_a_replay_batch(capfd):
    OUT.mkdir(parents=True, exist_ok=True)
    # A short folder (Windows path length), granted to the runner's account: initdb drops the Administrators group.
    work = Path(os.environ["RUNNER_TEMP"]) / "zz"
    work.mkdir()
    subprocess.run(["icacls", str(work), "/grant", f"{os.environ['USERNAME']}:(OI)(CI)F", "/Q"], check=True, stdout=subprocess.DEVNULL)
    pgbin = Path(os.environ["PGBIN"])
    fixture = Path(os.environ["ALBUM_HAVEN_FIXTURE_DISTRIBUTION"]) / "profiles/synthetic-production-library"
    assert (fixture / "manifest.json").is_file()
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("ALBUM_HAVEN", "DATABASE", "PG", "POSTGRES", "PYTEST"))}
    (work / "empty.pgpass").touch()
    env.update(PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1", PGPASSFILE=str(work / "empty.pgpass"), PGCLIENTENCODING="UTF8", PLAYWRIGHT_PROVIDER_PORT="4375")

    def say(text):
        with capfd.disabled():
            print(text, flush=True)
        with open(OUT / "report.txt", "a", encoding="utf-8") as report:
            report.write(text + "\n")

    def run(*args, cwd=REPO, check=True, timeout=1800, **more):
        done = subprocess.run([str(a) for a in args], cwd=cwd, env={**env, **more}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", timeout=timeout)
        if check and done.returncode:
            say(done.stdout[-6000:])
            raise AssertionError(f"{Path(str(args[0])).name} {args[1:4]} ended with {done.returncode}")
        return done.stdout

    say("processor: " + run("powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_Processor | Select-Object -First 1).Name").strip()
        + f", {os.cpu_count()} logical, {platform.platform()}")
    url = run("git", "remote", "get-url", "origin").strip()
    paths = {}
    for tree, commit in {**TREES, **JOINS}.items():
        paths[tree] = REPO
        if commit:
            paths[tree] = work / tree
            run("git", "fetch", "--no-tags", "--depth", "1", url, commit)
            run("git", "worktree", "add", "--detach", paths[tree], commit)
            (paths[tree] / "tests/py/zz_replay_shares_probe.py").write_bytes((REPO / "tests/py/zz_replay_shares_probe.py").read_bytes())

    data = work / "pgdata"
    run(pgbin / "initdb.exe", "-D", data, "-U", "postgres", "-A", "trust", "-E", "UTF8", "--no-data-checksums")
    # The server keeps pg_ctl's output handles, so they are not a pipe: the call would wait for the server's end.
    subprocess.run([str(pgbin / "pg_ctl.exe"), "-D", str(data), "-l", str(work / "server.log"), "-o", f"-p {PORT} -h 127.0.0.1 -c autovacuum=off -c shared_preload_libraries=pg_stat_statements,auto_explain"
                    " -c pg_stat_statements.track=all -c pg_stat_statements.track_planning=on", "-w", "start"],
                   env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=120)
    try:
        def psql(database, *args):
            return run(pgbin / "psql.exe", "-X", "-w", "-q", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1", "-p", PORT, "-U", "postgres", "-d", database, *args)

        psql("postgres", "-c", "create role album_haven_migrator nologin; create role album_haven_app nologin; create role album_haven_readonly nologin")

        broken = []
        plans = {}
        for tree in (*TREES, *JOINS):
            began = time.perf_counter()
            url = f"postgresql://album_haven_migrator_{tree}@127.0.0.1:{PORT}/album_haven_ci_{tree}"
            psql("postgres", "-c", f"create role album_haven_migrator_{tree} login inherit in role album_haven_migrator;"
                 f" create role album_haven_app_{tree} login inherit in role album_haven_app")
            psql("postgres", "-c", f"create database album_haven_ci_{tree} owner album_haven_migrator_{tree}")
            psql(f"album_haven_ci_{tree}", "-1", "-f", paths[tree] / "scripts/postgres/prepare_0083_pg_trgm_schema.sql")
            run(sys.executable, "-c", "import sys; sys.path.insert(0, '.'); from tests.e2e.support import isolatedPostgres as p; p.prepare_isolated_database(*sys.argv[1:])",
                url, url.replace("album_haven_migrator_", "album_haven_app_"), cwd=paths[tree])
            run(sys.executable, "scripts/ci/load-fixture-profile.py", "--fixture-root", fixture, "--profile", "synthetic-large-library", "--database-url", url,
                "--replace-existing", "--relation-projection", "ready", "--synthetic-scale-preset", "production-calibration", cwd=paths[tree], timeout=3000)
            size = psql(f"album_haven_ci_{tree}", "-tAc", "select pg_size_pretty(pg_database_size(current_database()))").strip()
            say(f"{tree} library loaded: {time.perf_counter() - began:.0f} s, {size}")
            if tree in JOINS:
                continue
            # A second library: most titles stand on one album, a few on many, thinning out. No trigger runs, so its links are worked out below.
            began = time.perf_counter()
            psql("postgres", "-c", f"create database album_haven_ci_{tree}_spread template album_haven_ci_{tree} owner album_haven_migrator_{tree}")
            psql(f"album_haven_ci_{tree}_spread", "-c", "set session_replication_role = replica; update library.local_tracks tracks set title = case when u < 0.6"
                 " then 'Own song ' || id else 'Shared song ' || floor(130000 * power((u - 0.6) / 0.4, 1.9)) end from (select id as of_id,"
                 " ('x' || substr(md5(track_key), 1, 8))::bit(32)::bigint / 4294967296.0::float8 as u from library.local_tracks) drawn where of_id = id")
            if tree != "main":
                run(sys.executable, "-c", "import sys; sys.path.insert(0, '.'); from tests.e2e.support import isolatedPostgres as p; from music_app.services.copy_folder_links import refresh_all_copy_folders_and_links as refresh\n"
                    "with p._connect(sys.argv[1]) as db: refresh(db, db.execute('select id from library.libraries order by id limit 1').fetchone()['id'])", url + "_spread", cwd=paths[tree])
            say(f"{tree} library with spread titles made: {time.perf_counter() - began:.0f} s, " + psql(f"album_haven_ci_{tree}_spread", "-tAc",
                "select count(*) || ' titles, one on at most ' || max(n) || ' songs' from (select count(*) as n from library.local_tracks group by library.duplicate_identity_text(title)) t").strip())

        def measure(tree, round_, shape, again=False, test="test_shares"):
            # A fresh copy of the tree's loaded library.
            source = tree
            psql("postgres", "-c", f"create database album_haven_ci_{tree}_run template album_haven_ci_{source}{'' if shape == SHAPES[0] else '_spread'} owner album_haven_migrator_{source}")
            place = f"@127.0.0.1:{PORT}/album_haven_ci_{tree}_run"
            psql(f"album_haven_ci_{tree}_run", "-c", "create extension pg_stat_statements")
            logged = (work / "server.log").stat().st_size
            began = time.perf_counter()
            text = run(sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "--tb=short", "tests/py/zz_replay_shares_probe.py::" + test, cwd=paths[tree],
                       ZZ_TREE=tree, ZZ_SHAPE=shape, ZZ_SUPER_URL=f"postgresql://postgres{place}", ZZ_ONLY_DIGEST=str(int(again)), ZZ_ROUND=str(round_), ZZ_LAST=str(int(round_ == ROUNDS)), ZZ_OUT=str(OUT / f"{tree}{'-again' if again else ''}.txt"),
                       ZZ_SETUP_URL=f"postgresql://album_haven_migrator_{source}{place}", ZZ_RUNTIME_URL=f"postgresql://album_haven_app_{source}{place}", check=False)
            if "1 passed" not in text:
                broken.append(f"{tree} {shape} round {round_}")
                say(text[-2500:])
            say(f"{tree} {shape}{', again' if again else ''} round {round_}: {time.perf_counter() - began:.0f} s")
            psql("postgres", "-c", f"drop database album_haven_ci_{tree}_run with (force)")
            if round_ == 1:
                plans[tree] = read_plans(work / "server.log", logged)

        # The head a second time, for what differs from itself.
        if TREES:
            measure("head", 1, SHAPES[0], again=True)
        for round_ in range(1, ROUNDS + 1):
            # In turns, and each round starts with another tree.
            turn = round_ % max(len(TREES), 1)
            order = list(TREES)[turn:] + list(TREES)[:turn]
            for tree in list(JOINS)[::1 if round_ % 2 else -1]:
                measure(tree, round_, SHAPES[0], test="test_saves_beside_the_pass")
            for shape in SHAPES[:1 if round_ == ROUNDS - 1 else 2]:
                for tree in order:
                    measure(tree, round_, shape)
            assert len(broken) < 4, broken
        # Then the joins alone: what each statement takes, and once more with the plans and the triggers' times.
        for round_, setting in ((ROUNDS + 1, ()), (ROUNDS + 2, ("log_min_duration = 50", "log_analyze = on", "log_buffers = on", "log_triggers = on", "log_nested_statements = on"))):
            for tree in JOINS:
                for one in setting:
                    psql("postgres", "-c", f"alter system set auto_explain.{one}")
                psql("postgres", "-c", "select pg_reload_conf()")
                logged = (work / "server.log").stat().st_size
                measure(tree, round_, SHAPES[0], test="test_joins_alone")
                psql("postgres", "-c", "alter system reset all")
                psql("postgres", "-c", "select pg_reload_conf()")
                if setting:
                    plans[tree] = read_plans(work / "server.log", logged)
    finally:
        subprocess.run([str(pgbin / "pg_ctl.exe"), "-D", str(data), "-m", "fast", "-w", "stop"], env=env, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
        for tree in (*JOINS, *TREES):
            if (OUT / f"{tree}.txt").exists():
                shown = [line for line in (OUT / f"{tree}.txt").read_text(encoding="utf-8").splitlines() if not line.startswith(("JSON ", "DIGEST ", "STAT ", "PAIR "))]
                say(f"\n######## {tree}\n" + "\n".join(shown))
    values, parts, digests = defaultdict(list), defaultdict(list), {}
    for tree in (*TREES, *JOINS, *(("head-again",) if TREES else ())):
        for line in (OUT / f"{tree}.txt").read_text(encoding="utf-8").splitlines():
            if line.startswith("DIGEST "):
                digests[tree] = json.loads(line[7:])
            if line.startswith("JSON ") and tree != "head-again":
                row = json.loads(line[5:])
                values[row["label"], tree].append(row["ms"])
                for name, (ms, _calls) in row["statements"].items():
                    parts[row["label"], tree, name].append(ms)
                for name, ms in row["python"].items():
                    parts[row["label"], tree, "python " + name].append(ms)
    say("\n######## milliseconds a batch: median (least to most) of the rounds")
    for (label, tree), found in values.items():
        say(f"{label:62} {tree:10} {statistics.median(found):10.2f} ({min(found):.2f} to {max(found):.2f}) of {len(found)}")
        shares = [(statistics.median(ms), name) for (of_label, of_tree, name), ms in parts.items() if (of_label, of_tree) == (label, tree)]
        for ms, name in sorted(shares, reverse=True)[:12]:
            say(f"{'':64}{ms:8.1f}  {name}")
    for tree, found in digests.items():
        tables = [name for name in found if not name.endswith(".*")]
        differ = {name: sorted(column for column in {**found[name + ".*"], **digests["head"].get(name + ".*", {})}
                               if found[name + ".*"].get(column) != digests["head"].get(name + ".*", {}).get(column))
                  for name in tables if found[name] != digests["head"].get(name)}
        say(f"after the first replay {tree} has {len(tables)} library tables; not equal to the head's, with the columns: {differ}")
    report_pairs(say, plans)
    assert not broken, broken


def report_pairs(say, plans):
    """Each join alone: how long it held the locks and its slowest statements; then the slowest plans with triggers."""
    for tree in JOINS:
        for line in (OUT / f"{tree}.txt").read_text(encoding="utf-8").splitlines():
            if not line.startswith("PAIR "):
                continue
            pair = json.loads(line[5:])
            say(f"\n######## {tree} round {pair['round']}: turn {pair['turn']}, pair {pair['pair']}, its artist has {pair['albums']} albums and {pair['songs']} songs; held {pair['held']} ms")
            if pair["round"] == ROUNDS + 1:
                for text, top, calls, plan, ran, count, blocks in pair["statements"]:
                    say(f"  {'sent  ' if top else 'inside'} calls {calls:7.0f}  plan {plan:7.1f}  run {ran:8.1f} ms  rows {count:9.0f}  blocks {blocks:10.0f}  {' '.join(text.split())[:190]}")
    for tree in JOINS:
        for ms, lines in plans.get(tree, [])[:12]:
            start = next((place for place, line in enumerate(lines) if "cost=" in line), 0)
            say(f"\n######## {tree}: {ms:.2f} ms, {' '.join(' '.join(lines[:start]).split())[:200]}")
            say("\n".join(line[:190] for line in [*lines[start:start + 45], "...", *(line for line in lines if line.startswith("Trigger "))]))


def read_plans(log, start):
    """The plans auto_explain logged since `start`, longest first: milliseconds and lines."""
    with open(log, encoding="utf-8", errors="replace") as text:
        text.seek(start)
        lines = text.read().splitlines()
    found, entry = [], None
    for line in lines:
        if head := re.search(r"LOG:  duration: ([\d.]+) ms  plan:", line):
            entry = (float(head[1]), [])
            found.append(entry)
        elif entry and line.startswith("\t"):
            entry[1].append(line[1:])
        else:
            entry = None
    return sorted(found, key=lambda plan: -plan[0])


def report_statements(say, plans):
    """What each statement of the split with choices costs a save, by Postgres's own statistics, beside the first tree."""
    rows, saves, texts = defaultdict(lambda: [0.0] * 5), defaultdict(int), {}
    for tree in JOINS:
        for line in (OUT / f"{tree}.txt").read_text(encoding="utf-8").splitlines():
            if not line.startswith("STAT "):
                continue
            saves[tree] += 1
            for text, top, *numbers in json.loads(line[5:]):
                text = " ".join(text.split())
                key = (hashlib.md5(text.encode()).hexdigest(), top)
                texts[key] = text
                rows[tree, key] = [have + more for have, more in zip(rows[tree, key], numbers)]
    def cost(tree, key):
        calls, plan, ran, count, blocks = (value / max(saves[tree], 1) for value in rows.get((tree, key), [0.0] * 5))
        return {"calls": calls, "plan": plan, "run": ran, "rows": count, "blocks": blocks}
    say(f"\n######## statements of the split with choices, a save, of {dict(saves)} saves")
    for tree in JOINS:
        tops = [cost(tree, key) for key in texts if key[1]]
        say(f"{tree:8} all sent: {sum(t['calls'] for t in tops):.1f} calls, plan {sum(t['plan'] for t in tops):.2f} ms, run {sum(t['run'] for t in tops):.2f} ms")
    first, *others = JOINS
    def extra(key):
        return max(abs(sum(cost(tree, key)[part] - cost(first, key)[part] for part in ("plan", "run"))) for tree in others)
    for number, key in enumerate(sorted(texts, key=extra, reverse=True)[:30], start=1):
        text = texts[key]
        writes = ", ".join(dict.fromkeys(re.findall(r"(?:insert into|delete from|update) (?:only )?[a-z_]+\.[a-z_]+", text)))
        say(f"{number:2}. {'sent' if key[1] else 'inside another'}: {text[:150]} ... [{len(text)} characters; {writes}]")
        for tree in JOINS:
            c = cost(tree, key)
            if c["calls"]:
                say(f"      {tree:8} calls {c['calls']:6.2f}  plan {c['plan']:7.2f} ms  run {c['run']:7.2f} ms  rows {c['rows']:8.1f}  blocks {c['blocks']:9.1f}")
    for tree in others:
        for ms, lines in plans.get(tree, [])[:10]:
            start = next((place for place, line in enumerate(lines) if "cost=" in line), 0)
            say(f"\n######## {tree}: {ms:.2f} ms, {' '.join(' '.join(lines[:start]).split())[:200]}")
            say("\n".join(line[:200] for line in lines[start:start + 90]))
