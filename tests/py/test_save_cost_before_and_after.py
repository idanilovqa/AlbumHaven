"""Test-only measurement, never merged: a whole tag save, the comparison that follows it and an approval, on the
released code (the save alone: it has no comparison), the earlier code and this one, in turns on one machine. Every run is a process of its own, from its own code and
migrations; the database is built anew for each. Statements are counted, never judged: the figures are printed."""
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

# The released version, and this line before the save works out each path once.
SIDES = {"released": "3d3d92ce1ad25a30934776dc7482217a9cc78a5a"}
OUT = "SAVE_COST_OUT"
NOW = datetime(2026, 12, 28, tzinfo=timezone.utc)
SIZES = {"12 songs": 12}
ROUNDS, WARM = 3, 1
# Every order of the three sides once: each side is first, second and third equally often.
ORDERS = (("released", "now"),) * 3
TEXT = "SAVE_COST_RELEASED_TEXT"
MEMORY = "SAVE_COST_MEMORY"
SAMPLED, PAUSE_SECONDS = (1, 2, 10, 50, 100, 150, 200), 130
PLANS = "SAVE_COST_PLANS"
SAVES = {"album renamed, no answer": ("all", {"album": "Copper Morning"}, None),
         "artist of all, continue": ("all", {"artist": "Lumo Duo"}, "continue")}


def _places(tmp_path):
    root = Path(__file__).parents[2]
    places = {"now": root}
    for side, sha in SIDES.items():
        places[side] = tmp_path / side
        for step in (["init", "-q", str(places[side])],
                     ["-C", str(places[side]), "fetch", "-q", "--depth", "1", "https://github.com/idanilovqa/AlbumHaven", sha],
                     ["-C", str(places[side]), "-c", "core.longpaths=true", "checkout", "-q", "--detach", sha]):
            subprocess.run(["git", *step], check=True, timeout=600)
        (places[side] / "tests" / "py" / Path(__file__).name).write_bytes(Path(__file__).read_bytes())
    return places


def _one_run(place, basetemp, **settings):
    return subprocess.run(
        [sys.executable, "-m", "pytest", f"tests/py/{Path(__file__).name}::test_one_run", "-q", "-x", f"--basetemp={basetemp}"],
        cwd=place, env={**os.environ, **settings}, timeout=2400, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        encoding="utf-8", errors="replace")


def test_what_a_save_connection_keeps_and_gains(tmp_path):
    """The private memory of the one connection saves use, after up to 200 of them, and what a save costs on it after a
    pause, beside the first save of a new connection."""
    places = _places(tmp_path)
    for turn, side in enumerate(("released", "now", "now", "released")):
        out = tmp_path / f"memory{turn}.json"
        run = _one_run(places[side], tmp_path / f"memory{turn}", **{OUT: str(out), MEMORY: "on"})
        assert run.returncode == 0, f"{side}, turn {turn}:\n{run.stdout[-9000:]}"
        for line in json.loads(out.read_text(encoding="utf-8")):
            _say(f"MEMORY {side}, turn {turn} | {line}")


def test_a_save_and_an_approval_before_and_after(tmp_path):
    places = _places(tmp_path)
    found = {side: [] for side in ("released", "now")}
    renames = {side: [] for side in found}
    for turn, side in enumerate(side for order in ORDERS for side in order):
        out = tmp_path / f"{turn}.jsonl"
        begun = time.monotonic()
        run = subprocess.run(
            [sys.executable, "-m", "pytest", f"tests/py/{Path(__file__).name}::test_one_run", "-q", "-x",
             f"--basetemp={tmp_path / f'run{turn}'}"],
            cwd=places[side], env={**os.environ, OUT: str(out), PLANS: "", TEXT: str(tmp_path / "released-text.json")}, timeout=2400,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        assert run.returncode == 0, f"{side}, turn {turn}:\n{run.stdout[-9000:]}"
        found[side].append({row["case"]: row for row in map(json.loads, out.read_text(encoding="utf-8").splitlines())})
        _say(f"{side}, turn {turn}: {time.monotonic() - begun:.0f} s")
        for case, row in found[side][-1].items():
            _say(f"PASS {turn} {side} | {case} | {row['statements']} statements, {statistics.median(row['ms']):.1f} ms"
                 f" | {row['note']}")
        renames[side].append(json.loads(Path(f"{out}.renames").read_text(encoding="utf-8")))
        for name, ms in renames[side][-1]["first"][:25]:
            _say(f"FIRST {side}, turn {turn} | {name} {ms:.1f} ms")
        for name, taken in renames[side][-1]["read"].items():
            _say(f"READ {side}, turn {turn} | {name} | {statistics.median(taken):.2f} ms [{min(taken):.2f} to {max(taken):.2f}]")
        if Path(f"{out}.plans").exists():
            for line in Path(f"{out}.plans").read_text(encoding="utf-8").splitlines():
                _say(f"PLAN {side} | {line}")
    _say("MEASURE case | side: statements, median ms (each run's median), of it in statements")
    for side, turns in renames.items():
        for number in range(len(turns[0]["ms"])):
            taken = [turn["ms"][number] for turn in turns]
            keys = [turn["keys"][number] for turn in turns] if number < len(turns[0]["keys"]) else None
            _say(f"RENAME {side} | the session's save {number + 1} | its main statement {statistics.median(taken):.1f} ms"
                 f" [{min(taken):.1f} to {max(taken):.1f}]" + (f" | explained: {keys[0][0]} key checks"
                 f" {statistics.median(key[1] for key in keys):.1f} ms, other triggers"
                 f" {statistics.median(key[2] for key in keys):.1f} ms, planned {statistics.median(key[3] for key in keys):.1f} ms,"
                 f" ran {statistics.median(key[4] for key in keys):.1f} ms" if keys else ""))
    for case in found["now"][0]:
        for before in SIDES:
            pairs = [(statistics.median(old[case]["ms"]), statistics.median(new[case]["ms"]))
                     for old, new in zip(found[before], found["now"]) if case in old]
            if pairs:
                _say(f"ROUNDS {case} | now faster than {before} in {sum(new < old for old, new in pairs)} of {len(pairs)}"
                     f" | {before} -> now by round: {', '.join(f'{old:.0f}->{new:.0f}' for old, new in pairs)}"
                     f" | median difference {statistics.median(new - old for old, new in pairs):+.1f} ms")
        for side, runs in found.items():
            rows = [run[case] for run in runs if case in run]
            if rows:
                _say(f"MEASURE {case} | {side}: {sorted({row['statements'] for row in rows})},"
                     f" {statistics.median(ms for row in rows for ms in row['ms']):.1f} ms"
                     f" {[round(statistics.median(row['ms']), 1) for row in rows]},"
                     f" {statistics.median(ms for row in rows for ms in row['sql_ms']):.1f} ms | {rows[0].get('note', '')}")
        for side in SIDES:
            before, now = ([run[case]["texts"] for run in found[one] if case in run] for one in (side, "now"))
            if not before:
                continue
            def of(runs, text):
                return statistics.mean(run.get(text, [0, 0])[0] for run in runs), max(run.get(text, [0, 0])[1] for run in runs)
            moved = sorted(((of(now, text)[0] - of(before, text)[0], text) for text in {*before[0], *now[0]}), reverse=True)
            for change, text in [*moved[:8], *moved[-8:]]:
                if abs(change) >= 0.5:
                    _say(f"STATEMENT {case} | {side} -> now {change:+.1f} ms | {of(before, text)[1]}x {of(before, text)[0]:.1f}"
                         f" -> {of(now, text)[1]}x {of(now, text)[0]:.1f} | {text}")


def _say(line):
    path = Path(__file__).parents[2] / "test-results" / "regression-gates" / "focused" / "save-cost.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as report:
        report.write(line + "\n")
    print(line, file=sys.__stdout__, flush=True)


# The statements whose plans are read: the save's main one, its songs' artists, and the comparison's two reads.
PLANNED = {"as separate_release_key;": "persist", "update library.local_tracks tracks set artist_id = edited": "song artists",
           "held where held.album_id = albums.id": "compared"}


def _plan_lines(name, document):
    """A plan's time, its triggers and the ten nodes that took longest themselves."""
    def nodes(node):
        yield node
        for child in node.get("Plans", ()):
            yield from nodes(child)

    def spent(node):
        return node["Actual Total Time"] * node["Actual Loops"]

    yield f"{name} | plan {document['Planning Time']:.1f} ms, run {document['Execution Time']:.1f} ms"
    for trigger in document.get("Triggers", ()):
        yield f"{name} | trigger {trigger['Trigger Name']} {trigger['Calls']}x {trigger['Time']:.1f} ms"
    every = [(spent(node) - sum(map(spent, node.get("Plans", ()))), node) for node in nodes(document["Plan"])]
    for own, node in sorted(every, key=lambda one: -one[0])[:10]:
        yield (f"{name} | {own:.1f} ms | {node['Node Type']} {node.get('Operation', '')} {node.get('Relation Name', '')}"
               f" {node.get('Index Name', '')} {node.get('CTE Name', '')} {node.get('Function Name', '')}"
               f" | {node.get('Subplan Name', '')} | {node['Actual Rows']} rows {node['Actual Loops']}x"
               f" | removed {node.get('Rows Removed by Filter', 0)} | {str(node.get('Filter', ''))[:160]}")


def _profile_lines(name, profile, saves):
    """Where the app's own time goes: per function and save, its own time and with what it calls, app code by both."""
    import pstats

    rows = []
    for (path, line, function), (_calls, calls, own, whole, _callers) in pstats.Stats(profile).stats.items():
        place = path.replace("\\", "/")
        place = place[place.index("music_app/"):] if "music_app/" in place else place.rsplit("/", 1)[-1]
        rows.append((1000 * own / saves, 1000 * whole / saves, calls / saves, f"{place}:{line} {function}"))
    yield f"{name} | all of it {sum(row[0] for row in rows):.1f} ms"
    for kind, chosen in (("own", sorted(rows, reverse=True)[:30]),
                         ("whole", sorted((row for row in rows if "music_app/" in row[3]), key=lambda row: -row[1])[:70])):
        for own, whole, calls, function in chosen:
            yield f"{name} | by {kind} | own {own:.1f} | whole {whole:.1f} | {calls:.0f}x | {function}"


def test_one_run(watcher_repair_inventory, monkeypatch):  # noqa: F811
    import psycopg

    from music_app.services import postgres_connections
    try:
        from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
        from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
    except ImportError:  # the released code
        MusicBrainzCorrectionService = None
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    from music_app.services.tag_edit_intents_postgres import PostgresTagEditIntentRepository
    from tests.e2e.support import isolatedPostgres
    from tests.py.test_edits_always_save_postgres import _hold_background_owners

    counted, planned = {"n": 0, "texts": {}}, {"case": None, "busy": False, "lines": [], "keys": [], "first": [], "text": None, "saver": None}

    def plan(cursor, args):
        """The statement's plan with its real times, taken back before the statement itself runs."""
        name = next((name for mark, name in PLANNED.items()
                     if args and isinstance(args[0], str) and mark in " ".join(args[0].split())), None)
        if name is None:
            return
        planned["busy"] = True
        try:
            with cursor.connection.transaction(force_rollback=True):
                row = cursor.connection.execute("explain (analyze, format json) " + args[0], *args[1:2]).fetchone()
                document = (row["QUERY PLAN"] if isinstance(row, dict) else row[0])[0]
            if name == "persist":
                planned["first"] = planned["first"] or sorted(
                    ((one["Trigger Name"] if not one["Trigger Name"].startswith("RI_") else f"key check on {one['Relation']}",
                      one["Time"]) for one in document["Triggers"]), key=lambda one: -one[1])
                planned["text"] = planned["text"] or (args[0], args[1])
                keys, others = ([one["Time"] for one in document["Triggers"] if one["Trigger Name"].startswith("RI_") is wanted]
                                for wanted in (True, False))
                planned["keys"].append((len(keys), sum(keys), sum(others), document["Planning Time"], document["Execution Time"]))
            planned["lines"] += [f"{planned['case']} | {line}" for line in _plan_lines(name, document)]
        finally:
            planned["busy"] = False

    for name in ("execute", "executemany"):
        def counting(self, *args, _run=getattr(psycopg.Cursor, name), **kwargs):
            if planned["case"] and not planned["busy"]:
                plan(self, args)
            counted["n"] += 1
            if args and isinstance(args[0], str) and "as separate_release_key;" in args[0]:
                planned["saver"] = self.connection
            begun = time.perf_counter()
            try:
                return _run(self, *args, **kwargs)
            finally:
                query = args[0] if args else kwargs["query"]
                text = query if isinstance(query, str) else query.decode() if isinstance(query, bytes) else repr(query)
                timed = counted["texts"].setdefault(text, [0.0, 0])
                timed[0] += 1000 * (time.perf_counter() - begun)
                timed[1] += 1
        monkeypatch.setattr(psycopg.Cursor, name, counting)

    def measured(case, work, into):
        counted.update(n=0, texts={})
        begun = time.perf_counter()
        result = work()
        into.setdefault(case, []).append((1000 * (time.perf_counter() - begun), counted["n"], counted["texts"]))
        counted.update(n=0, texts={})  # What follows is no part of the case.
        return result

    fixture, state, songs = watcher_repair_inventory, {}, {}

    def album(title, count):
        for number in range(1, count + 1):
            entry = fixture.entry(f"Band {title}/{title}/{number:03}.flac", artist=f"Band {title}", album=title)
            entry.update(album_artist=f"Band {title}", artists=[f"Band {title}"], title=f"Song {number}", track_number=number)
            state[entry["path"]] = entry
            songs.setdefault(title, []).append(entry["path"])

    for size, count in SIZES.items():
        album(f"Harbour {count}", count)
        album(f"Lantern {count}", count)
    for index in range(300):
        album(f"Other {index}", 10)
    fixture.seed(*state.values())
    setup = isolatedPostgres._connect(fixture.setup_url)

    def match(title, credit, number, count):
        """The album's release, stored anew: every song under ``credit``."""
        if MusicBrainzCorrectionService is None:
            return
        group, release = (f"00000000-0000-4000-8000-000000{kind}{number:04}" for kind in ("0a", "0b"))
        parts = [{"name": credit, "artist_name": credit}]
        media = [{"position": 1, "tracks": [{"position": n, "title": f"Song {n}", "artist_credit": parts}
                                            for n in range(1, count + 1)]}]
        setup.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                      " values (%s, %s, %s) on conflict do nothing", (group, title, NOW))
        setup.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media,"
                      " refreshed_at) values (%s, %s, %s, %s::jsonb, %s::jsonb, %s) on conflict do nothing",
                      (release, group, title, json.dumps(parts), json.dumps(media), NOW))
        # The line before the cures cannot rename an album that was looked up (0981).
        setup.execute("delete from ops.musicbrainz_lookup_requests")
        for table in ("local_album_tag_exceptions", "local_album_musicbrainz_releases"):
            setup.execute(f"delete from library.{table} where album_key in"
                          " (select album_key from library.local_albums where title = %s)", (title,))
        setup.execute("insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
                      " release_mbid, decision_source, matcher_version, observed_at, match_quality) select library_id,"
                      " album_key, 'release', %s, %s, 'automatic', 1, %s, 'order_exact' from library.local_albums"
                      " where title = %s", (group, release, NOW, title))
        setup.commit()

    def one(sql, *values):
        row = setup.execute(sql, values).fetchone()
        setup.commit()
        return next(iter(row.values()))

    queued = _hold_background_owners(monkeypatch)
    adapter, intents = PostgresScanCacheAdapter(fixture.config), PostgresTagEditIntentRepository(fixture.config)
    if MusicBrainzCorrectionService is not None:
        repository = MusicBrainzCorrectionsPostgresRepository(fixture.config)
        service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    for number, count in enumerate(SIZES.values(), 1):
        match(f"Harbour {count}", f"Band Harbour {count}", number, count)
        match(f"Lantern {count}", "Robin Example", number + 10, count)
    setup.autocommit = True
    setup.execute("analyze")
    setup.autocommit = False
    if MusicBrainzCorrectionService is not None:
        repository.refresh()

    def save(paths, values, choice):
        """A save as the route makes it, without writing the files: its intent, its check and its one transaction."""
        previous = {path: dict(state[path]) for path in paths}
        updated = {path: {**state[path], **values, **({"artists": [values["artist"]]} if "artist" in values else {})}
                   for path in paths}
        options = {"changed_paths": set(paths), "previous_file_entries": previous, "updated_file_entries": updated,
                   "changed_field_names": set(values)}
        lease = intents.intent_lease()
        try:
            intent = lease.prepare_intent(library_root_identity="measured", changes=[
                {"path": path, "old_values": {field: state[path][field] for field in values}, "requested_values": values}
                for path in paths], **(
                {"match_choice": (choice, None)} if choice and MusicBrainzCorrectionService is not None else {}))
            intents.mark_files_verified(intent)
            adapter.validate_structural_tag_edit(**options)
            adapter.persist_structural_tag_edit(**options, before_commit=lambda connection: intents.complete_in_transaction(
                connection, intent, exception_updates={}))
        finally:
            lease.release()
        state.update(updated)

    def on_one_connection():
        """What the saves' own connection holds after 1 to 200 saves of four kinds, and its save after a pause."""
        def private_mb(pid):
            found = subprocess.run(["powershell", "-NoProfile", "-Command", f"(Get-Process -Id {pid}).PrivateMemorySize64"],
                                   check=True, capture_output=True, text=True, timeout=60)
            return int(found.stdout.strip()) / 1048576

        def rename(number):
            counted.update(n=0, texts={})
            begun = time.perf_counter()
            save(songs[title], {"album": title if number % 2 else "Copper Morning"}, None)
            whole = 1000 * (time.perf_counter() - begun)
            main = next(ms for text, (ms, _times) in counted["texts"].items()
                        if "as separate_release_key;" in " ".join(text.split()))
            return f"main statement {main:.1f} ms, whole save {whole:.1f} ms"

        lines, title = [], f"Harbour {min(SIZES.values())}"
        band = f"Band {title}"
        kinds = (("all", {"album": "Copper Morning"}, {"album": title}), ("all", {"artist": "Lumo Duo"}, {"artist": band}),
                 ("all", {"album_artist": "Lumo Duo"}, {"album_artist": band}), ("one", {"artist": "Lumo Duo"}, {"artist": band}))
        with postgres_connections.user_save_connections():
            postgres_connections.close_pools()
            lines.append(f"first rename of a new connection: {rename(0)}")
            pid = planned["saver"].info.backend_pid
            lines.append(f"after 1 save | {private_mb(pid):.1f} MB")
            rename(1)
            for number in range(2, max(SAMPLED)):
                which, there, back = kinds[number // 2 % len(kinds)]
                save(songs[title] if which == "all" else songs[title][:1], back if number % 2 else there, None)
                queued.run_owners()
                if number + 1 in SAMPLED:
                    same = "the same" if planned["saver"].info.backend_pid == pid else "ANOTHER"
                    kept = planned["saver"].execute("select count(*) as n, count(distinct statement) as texts"
                                                    " from pg_prepared_statements").fetchone()
                    planned["saver"].rollback()
                    lines.append(f"after {number + 1} saves | {private_mb(planned['saver'].info.backend_pid):.1f} MB"
                                 f" | {kept['n']} statements kept | {same} connection")
            time.sleep(PAUSE_SECONDS)
            lines.append(f"rename after a pause of {PAUSE_SECONDS} s: {rename(0)}"
                         f" | {'the same' if planned['saver'].info.backend_pid == pid else 'another'} connection")
            rename(1)
            postgres_connections.close_pools()
            lines.append(f"first rename of a new connection, again: {rename(0)}")
            rename(1)
        return lines

    if os.environ.get(MEMORY):
        Path(os.environ[OUT]).write_text(json.dumps(on_one_connection()), encoding="utf-8")
        setup.close()
        isolatedPostgres.quiesce_background_executors()
        postgres_connections.close_pools()
        return

    def renamed_in_a_new_session(plans):
        """The time of the main statement of ten saves that rename an album of 12 songs and back, from a session's first."""
        postgres_connections.close_pools()
        taken, title = [], f"Harbour {min(SIZES.values())}"
        for number in range(10):
            planned["case"] = "rename" if plans else None
            counted.update(n=0, texts={})
            save(songs[title], {"album": title if number % 2 else "Copper Morning"}, None)
            taken.append(next(ms for text, (ms, _times) in counted["texts"].items()
                              if "as separate_release_key;" in " ".join(text.split())))
            planned["case"] = None
            queued.run_owners()
        return taken

    taken = renamed_in_a_new_session(False)
    renamed_in_a_new_session(True)
    planned["lines"].clear()

    def read_times():
        """How long the server takes to read the main statement, without planning or running it: this code's text, that
        text without each part it gained, and the released text on this database."""
        from psycopg._queries import PostgresQuery
        from psycopg.adapt import Transformer

        text, params = planned["text"]
        texts, kept = {"own text": text}, Path(os.environ[TEXT])
        if MusicBrainzCorrectionService is None:
            kept.write_text(json.dumps(text), encoding="utf-8")
        else:
            texts["the released text here"] = json.loads(kept.read_text(encoding="utf-8"))
            a, b = text.index("-- What tells whether a move can touch"), text.index("as source_kept_together,")
            texts["without the keep-together columns"] = text[:a] + text[b + len("as source_kept_together,"):]
            a = text.index("and case when library.local_album_featured_artists.metadata ? 'filed_by_choice'")
            b = text.index("validated_source_album.artist_id end", a) + len("validated_source_album.artist_id end")
            texts["without the filed-by-choice rule"] = text[:a] + text[b:]
        taken = {name: [] for name in texts}
        for number in range(23):
            for name, one_text in texts.items():
                query = PostgresQuery(Transformer(setup))
                query.convert(one_text, params)
                begun = time.perf_counter()
                result = setup.pgconn.prepare(b"read", query.query, query.types)
                spent = 1000 * (time.perf_counter() - begun)
                assert not result.error_message, (name, result.error_message)
                setup.execute("deallocate read")
                if number > 2:
                    taken[name].append(spent)
        setup.rollback()
        return taken

    with open(f"{os.environ[OUT]}.renames", "w", encoding="utf-8") as out:
        json.dump({"ms": taken, "keys": planned["keys"][:10], "first": planned["first"], "read": read_times()}, out)
    match(f"Harbour {min(SIZES.values())}", f"Band Harbour {min(SIZES.values())}", 1, min(SIZES.values()))
    if MusicBrainzCorrectionService is not None:
        repository.refresh()
    postgres_connections.close_pools()

    results, notes = {}, {}
    for number, (size, count) in enumerate(SIZES.items(), 1):
        title, band = f"Harbour {count}", f"Band Harbour {count}"
        for name, (which, values, choice) in SAVES.items():
            paths = songs[title] if which == "all" else songs[title][:1]
            for _round in range(ROUNDS):
                measured(f"{size}: save, {name}", lambda: save(paths, values, choice), results)
                if MusicBrainzCorrectionService is not None:
                    measured(f"{size}: comparison after, {name}", repository.refresh, results)
                    if choice:
                        kept = one("select count(*) from library.local_album_tag_exceptions kept join library.local_albums"
                                   " albums on albums.album_key = kept.album_key where albums.title = %s", title)
                        matched = one("select count(*) from library.local_album_musicbrainz_releases decision"
                                      " join library.local_albums albums on albums.album_key = decision.album_key"
                                      " where albums.title = %s and decision.state = 'release'", title)
                        notes[f"{size}: save, {name}"] = f"kept {kept}, matched {matched}"
                save(paths, {field: {"album": title}.get(field, band) for field in values}, None)
                queued.run_owners()
                match(title, band, number, count)
                if MusicBrainzCorrectionService is not None:
                    repository.refresh()
        if MusicBrainzCorrectionService is None:
            continue
        key = one("select album_key from library.local_albums where title = %s", f"Lantern {count}")
        for _round in range(ROUNDS):
            rows = [{field: row[field] for field in ("field", "disc_number", "track_number", "current_value", "proposed_value")}
                    | {"album_key": key} for row in repository.album_rows(album_key=key)
                    if (row["mode"], row["state"]) == ("review", "pending")]
            assert rows, "the album's artist waits"
            decided = measured(f"{size}: approval", lambda: service.decide_rows(
                action="approve", section="review", rows=rows, actor_account_id=None), results)
            notes[f"{size}: approval"] = f"{decided} of {len(rows)} rows"
            service.decide_rows(action="unapprove", section="review", rows=rows, actor_account_id=None)
            queued.run_owners()
            repository.refresh()
    if os.environ.get(PLANS):
        title, band = f"Harbour {max(SIZES.values())}", f"Band Harbour {max(SIZES.values())}"
        for name in ("artist of all, continue", "album renamed, no answer"):
            import cProfile

            _which, values, choice = SAVES[name]
            profile, saves = cProfile.Profile(), 5
            for _round in range(saves):
                profile.enable()
                save(songs[title], values, choice)
                profile.disable()
                if MusicBrainzCorrectionService is not None:
                    repository.refresh()
                save(songs[title], {field: {"album": title}.get(field, band) for field in values}, None)
                queued.run_owners()
                match(title, band, 2, max(SIZES.values()))
                if MusicBrainzCorrectionService is not None:
                    repository.refresh()
            planned["lines"] += [f"profile, {name} | {line}" for line in _profile_lines("save", profile, saves)]
        for name in ("artist of all, continue", "album renamed, no answer"):
            _which, values, choice = SAVES[name]
            planned["case"] = f"save, {name}"
            save(songs[title], values, choice)
            if MusicBrainzCorrectionService is not None:
                planned["case"] = f"comparison after, {name}"
                repository.refresh()
            planned["case"] = None
            save(songs[title], {field: {"album": title}.get(field, band) for field in values}, None)
            queued.run_owners()
            match(title, band, 2, max(SIZES.values()))
            if MusicBrainzCorrectionService is not None:
                repository.refresh()
        assert planned["lines"], "no statement was planned"
        Path(f"{os.environ[OUT]}.plans").write_text("\n".join(planned["lines"]), encoding="utf-8")
    setup.close()
    isolatedPostgres.quiesce_background_executors()
    postgres_connections.close_pools()
    with open(os.environ[OUT], "w", encoding="utf-8") as out:
        for case, rounds in results.items():
            warm = rounds[WARM:]
            texts = {}
            for _ms, _n, timed in warm:
                for text, (ms, times) in timed.items():
                    short = " ".join(text.split())
                    short = f"{hashlib.sha256(short.encode()).hexdigest()[:6]} {short[:150]} … {short[-60:]}"
                    known = texts.setdefault(short, [0.0, 0])
                    known[0] += ms / len(warm)
                    known[1] += times
            out.write(json.dumps({
                "case": case, "ms": [ms for ms, _n, _t in warm], "statements": warm[-1][1], "note": notes.get(case, ""),
                "sql_ms": [sum(ms for ms, _times in timed.values()) for _ms, _n, timed in warm],
                "texts": {text: [ms, round(times / len(warm), 1)] for text, (ms, times) in texts.items()}}) + "\n")


# One of the two in each process, so that neither is skipped.
if OUT in os.environ:
    del test_a_save_and_an_approval_before_and_after
else:
    del test_one_run
