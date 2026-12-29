"""Test-only measurement, never merged: a whole tag save, the comparison that follows it and an approval, on the
earlier code and on this one, in turns on one machine. Every run is a process of its own, from its own code and
migrations; the database is built anew for each. Statements are counted, never judged: the figures are printed."""
import json
import os
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401

EARLIER = "0b4f592d9510ad909885426d959392f984f923cc"
OUT = "SAVE_COST_OUT"
NOW = datetime(2026, 12, 28, tzinfo=timezone.utc)
SIZES = {"12 songs": 12, "150 songs": 150}
ROUNDS, WARM = 8, 2
SAVES = {"album renamed, no answer": ("all", {"album": "Copper Morning"}, None),
         "album artist of all, continue": ("all", {"album_artist": "Lumo Duo"}, "continue"),
         "artist of one, continue": ("one", {"artist": "Lumo Duo"}, "continue"),
         "artist of one, unlink": ("one", {"artist": "Lumo Duo"}, "unlink"),
         "artist of all, continue": ("all", {"artist": "Lumo Duo"}, "continue")}


def test_a_save_and_an_approval_before_and_after(tmp_path):
    root = Path(__file__).parents[2]
    earlier = tmp_path / "earlier"
    for step in (["init", "-q", str(earlier)],
                 ["-C", str(earlier), "fetch", "-q", "--depth", "1", "https://github.com/idanilovqa/AlbumHaven", EARLIER],
                 ["-C", str(earlier), "-c", "core.longpaths=true", "checkout", "-q", "--detach", EARLIER]):
        subprocess.run(["git", *step], check=True, timeout=600)
    (earlier / "tests" / "py" / Path(__file__).name).write_bytes(Path(__file__).read_bytes())
    found = {"before": [], "after": []}
    for turn, side in enumerate(("before", "after", "after", "before")):
        out = tmp_path / f"{turn}.jsonl"
        begun = time.monotonic()
        run = subprocess.run(
            [sys.executable, "-m", "pytest", f"tests/py/{Path(__file__).name}::test_one_run", "-q", "-x",
             f"--basetemp={tmp_path / f'run{turn}'}"],
            cwd=earlier if side == "before" else root, env={**os.environ, OUT: str(out)}, timeout=1800,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        assert run.returncode == 0, f"{side}, turn {turn}:\n{run.stdout[-9000:]}"
        found[side].append([json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()])
        _say(f"{side}, turn {turn}: {time.monotonic() - begun:.0f} s")
    cases = {side: {} for side in found}
    for side, runs in found.items():
        for rows in runs:
            for row in rows:
                cases[side].setdefault(row["case"], []).append(row)
    assert list(cases["before"]) == list(cases["after"]) and len(cases["after"]) == 2 * (2 * len(SAVES) + 1)
    _say("MEASURE case | statements before -> after | median ms before -> after | each run's median before / after")
    for case, before in cases["before"].items():
        after = cases["after"][case]
        def median(rows):
            return statistics.median(ms for row in rows for ms in row["ms"])
        _say(f"MEASURE {case} | {sorted({row['statements'] for row in before})} -> {sorted({row['statements'] for row in after})}"
             f" | {median(before):.1f} -> {median(after):.1f}"
             f" | {[round(median([row]), 1) for row in before]} / {[round(median([row]), 1) for row in after]}")


def _say(line):
    path = Path(__file__).parents[2] / "test-results" / "regression-gates" / "focused" / "save-cost.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as report:
        report.write(line + "\n")
    print(line, file=sys.__stdout__, flush=True)


def test_one_run(watcher_repair_inventory, monkeypatch):  # noqa: F811
    import psycopg

    from music_app.services import postgres_connections
    from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    from music_app.services.tag_edit_intents_postgres import PostgresTagEditIntentRepository
    from tests.e2e.support import isolatedPostgres
    from tests.py.test_edits_always_save_postgres import _hold_background_owners

    counted = {"n": 0}
    for name in ("execute", "executemany"):
        def counting(self, *args, _run=getattr(psycopg.Cursor, name), **kwargs):
            counted["n"] += 1
            return _run(self, *args, **kwargs)
        monkeypatch.setattr(psycopg.Cursor, name, counting)

    def measured(case, work, into):
        counted["n"], begun = 0, time.perf_counter()
        result = work()
        into.setdefault(case, []).append((1000 * (time.perf_counter() - begun), counted["n"]))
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
        group, release = (f"00000000-0000-4000-8000-0000000{kind}{number:04}" for kind in ("0a", "0b"))
        parts = [{"name": credit, "artist_name": credit}]
        media = [{"position": 1, "tracks": [{"position": n, "title": f"Song {n}", "artist_credit": parts}
                                            for n in range(1, count + 1)]}]
        setup.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                      " values (%s, %s, %s) on conflict do nothing", (group, title, NOW))
        setup.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media,"
                      " refreshed_at) values (%s, %s, %s, %s::jsonb, %s::jsonb, %s) on conflict do nothing",
                      (release, group, title, json.dumps(parts), json.dumps(media), NOW))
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
    repository = MusicBrainzCorrectionsPostgresRepository(fixture.config)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    for number, count in enumerate(SIZES.values(), 1):
        match(f"Harbour {count}", f"Band Harbour {count}", number, count)
        match(f"Lantern {count}", "Robin Example", number + 10, count)
    setup.autocommit = True
    setup.execute("analyze")
    setup.autocommit = False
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
                for path in paths], **({"match_choice": (choice, None)} if choice else {}))
            intents.mark_files_verified(intent)
            adapter.validate_structural_tag_edit(**options)
            adapter.persist_structural_tag_edit(**options, before_commit=lambda connection: intents.complete_in_transaction(
                connection, intent, exception_updates={}))
        finally:
            lease.release()
        state.update(updated)

    results = {}
    for number, (size, count) in enumerate(SIZES.items(), 1):
        title, band = f"Harbour {count}", f"Band Harbour {count}"
        for name, (which, values, choice) in SAVES.items():
            paths = songs[title] if which == "all" else songs[title][:1]
            for _round in range(ROUNDS):
                measured(f"{size}: save, {name}", lambda: save(paths, values, choice), results)
                measured(f"{size}: comparison after, {name}", repository.refresh, results)
                if "artist" in values:
                    kept = one("select count(*) from library.local_album_tag_exceptions kept join library.local_albums albums"
                               " on albums.album_key = kept.album_key where albums.title = %s and kept.field = 'artist'", title)
                    matched = one("select count(*) from library.local_album_musicbrainz_releases decision"
                                  " join library.local_albums albums on albums.album_key = decision.album_key"
                                  " where albums.title = %s and decision.state = 'release'", title)
                    assert (kept, matched) == ((0, 0) if choice == "unlink" else (len(paths), 1)), (size, name)
                save(paths, {field: {"album": title}.get(field, band) for field in values}, None)
                queued.run_owners()
                match(title, band, number, count)
                repository.refresh()
        key = one("select album_key from library.local_albums where title = %s", f"Lantern {count}")
        for _round in range(ROUNDS):
            rows = [{field: row[field] for field in ("field", "disc_number", "track_number", "current_value", "proposed_value")}
                    | {"album_key": key} for row in repository.album_rows(album_key=key)
                    if (row["mode"], row["state"]) == ("review", "pending")]
            assert len(rows) == count + 1, "the album's artist and every song's wait"
            assert measured(f"{size}: approval of {len(rows)} rows", lambda: service.decide_rows(
                action="approve", section="review", rows=rows, actor_account_id=None), results) == len(rows)
            service.decide_rows(action="unapprove", section="review", rows=rows, actor_account_id=None)
            queued.run_owners()
            repository.refresh()
    setup.close()
    isolatedPostgres.quiesce_background_executors()
    postgres_connections.close_pools()
    with open(os.environ[OUT], "w", encoding="utf-8") as out:
        for case, rounds in results.items():
            warm = rounds[WARM:]
            out.write(json.dumps({"case": case, "ms": [ms for ms, _n in warm], "statements": warm[-1][1]}) + "\n")


# One of the two in each process, so that neither is skipped.
if OUT in os.environ:
    del test_a_save_and_an_approval_before_and_after
else:
    del test_one_run
