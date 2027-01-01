"""Trial only, never merged: what building the albums costs inside a scan's batch of 200 albums, by function, and whether
the second building (the album credits') ever says something else than the first. Made-up songs; GitHub only."""
from __future__ import annotations

import cProfile
import io
import json
import os
import pstats
import re
from collections import Counter, defaultdict
from statistics import median
from time import perf_counter

import pytest

from music_app.services import scan_cache_persistence as persistence
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_scan_batch_writes_postgres import _entries

ALBUMS = 200


def _titles(number, entry):
    if entry["track_number"] == 1:
        entry.update(title=f"Changed {number}", mtime=entry["mtime"] + number)


def _guests(number, entry):
    if entry["track_number"] in (3, 4):
        entry.update(artist=f"{entry['artist']} feat. Guest {number}", mtime=entry["mtime"] + number)


def _years(number, entry):
    if entry["track_number"] == 2:
        entry.update(year=1990 + number, genre="Jazz", mtime=entry["mtime"] + number)


def _covers(number, entry):
    if int(entry["album"].split()[1]) % 2:
        entry.update(cover_path=entry["path"].rsplit("\\", 1)[0] + "\\cover.jpg", mtime=entry["mtime"] + number)


CHANGES = {"titles": _titles, "guests": _guests, "years": _years, "covers": _covers}


def _plain(value):
    return json.dumps(persistence._jsonb_compatible(value), sort_keys=True, default=str)


def _used(rows_of, songs):
    """What a publication takes from a building for the album that holds `songs`: its year, cover, artists and credits.
    An album is found by its songs: the first building's keys have been renamed to the stored ones, the second's not."""
    _artists, albums, featured, tracks, _files = rows_of
    places = {row["track_key"]: row["album_key"] for row in tracks}
    keys = {places[song] for song in songs if song in places}
    rows = [row for row in albums if row["album_key"] in keys]
    said = [persistence._jsonb_compatible(row["metadata"]) for row in rows]
    return {
        "albums": len(rows),
        "year": next((row["release_year"] for row in rows if row["release_year"] is not None), None),
        "cover": next((row["cover_path"] for row in rows if row["cover_path"]), None),
        "cover details": [{field: one.get(field) for field in persistence._ALBUM_COVER_METADATA_FIELDS} for one in said],
        "artists": [one["artists"] for one in said],
        "compilation": [one["is_compilation"] for one in said],
        "credits": sorted({(row["artist_key"], row["featured_kind"]) for row in featured if row["album_key"] in keys}),
    }


@pytest.mark.skipif(os.environ.get("GITHUB_ACTIONS") != "true", reason="a measurement for GitHub runners")
def test_second_build(watcher_repair_inventory, monkeypatch, capsys):  # noqa: F811
    fixture = watcher_repair_inventory
    entries = _entries(fixture, ALBUMS)
    fixture.seed(*entries.values())
    spent, seen, given, lean = defaultdict(lambda: [0, 0.0]), [], [], []

    def say(text):
        with capsys.disabled():
            print(f"[second-build] {text}", flush=True)

    def timed(name, keep=None):
        original = getattr(persistence, name)

        def run(*arguments, **options):
            if keep is not None and len(arguments[0]) <= 100 and lean:
                options["include_track_inventory"] = False  # the album credits throw the songs' rows away
            begun = perf_counter()
            result = original(*arguments, **options)
            spent[name][0] += 1
            spent[name][1] += (perf_counter() - begun) * 1000
            if keep is not None:
                keep.append(result)
            return result

        monkeypatch.setattr(persistence, name, run)

    for name in ("_targeted_surviving_file_entry", "_load_targeted_album_file_rows", "_publish_album_credits",
                 "_file_cache_with_inferred_blank_album_memberships"):
        timed(name)
    timed("_inventory_rows_from_albums", seen)
    build = fixture.adapter._build_albums

    def built(*arguments, **options):
        given.append({path: dict(entry) for path, entry in arguments[0].items()})
        begun = perf_counter()
        result = build(*arguments, **options)
        entry = spent["build_albums, first" if len(arguments[0]) > 100 else "build_albums, album by album"]
        entry[0] += 1
        entry[1] += (perf_counter() - begun) * 1000
        return result

    fixture.adapter._build_albums = built
    figures = defaultdict(list)

    def batch(number, change, profile=None):
        brought = {path: dict(entry) for path, entry in entries.items()}
        for entry in brought.values():
            change(number, entry)
        entries.update(brought)
        spent.clear()
        seen.clear()
        given.clear()
        begun = perf_counter()
        if profile is not None:
            profile.enable()
        fixture.adapter.persist_targeted_inventory_mutation(
            root_id="repair-main", active_file_entries=brought, rebase_under_lock=lambda _latest: brought, caller="scan_batch")
        if profile is not None:
            profile.disable()
        return (perf_counter() - begun) * 1000

    batch(1, _titles)
    for number in range(2, 12):
        lean[:] = [True] if number % 2 else []
        which = "without the songs' rows" if lean else "as now"
        figures[f"whole batch, {which}"].append(batch(number, _titles))
        for name, (count, ms) in spent.items():
            figures[f"{name} ({count}x), {which}"].append(ms)
    lean.clear()
    for name, times in sorted(figures.items(), key=lambda item: -median(item[1])):
        say(f"{median(times):8.1f} ms {median(times) / ALBUMS:6.2f} an album  {name}")

    for number, (name, change) in enumerate(CHANGES.items(), 12):
        batch(number, change)
        fields, results, examples = Counter(), Counter(), {}
        main = max(at for at, one in enumerate(given) if len(one) > 100)  # the publication's own building of the whole batch
        for entries_given, rows_of in zip(given[main + 1:], seen[main + 1:], strict=True):
            for path in entries_given.keys() - given[main].keys():
                fields["a song the first building did not have"] += 1
            for path in entries_given.keys() & given[main].keys():
                one, other = given[main][path], entries_given[path]
                for field in one.keys() | other.keys():
                    if _plain(one.get(field)) != _plain(other.get(field)):
                        fields[field] += 1
                        examples.setdefault(field, (_plain(one.get(field))[:60], _plain(other.get(field))[:60]))
            songs = [row["track_key"] for row in rows_of[3]]
            # The second building's credits all belong to the one stored album, whatever key its rows carry.
            first, later = _used(seen[main], songs), _used(rows_of, songs)
            later["credits"] = sorted({(row["artist_key"], row["featured_kind"]) for row in rows_of[2]})
            for field in first:
                if _plain(first[field]) != _plain(later[field]):
                    results[field] += 1
                    examples.setdefault(f"result {field}", (_plain(first[field])[:120], _plain(later[field])[:120]))
        say(f"{name}: {len(seen) - main - 1} albums built again; input fields that differ, in songs: {dict(fields)}")
        say(f"{name}: results used that differ, in albums: {dict(results)}")
        for field, (one, other) in sorted(examples.items()):
            say(f"  {name}, {field}: first {one}, second {other}")

    profile = cProfile.Profile()
    ms = batch(30, _titles, profile)
    say(f"with the profiler {ms:.0f} ms")
    for order, lines in (("cumulative", 60), ("tottime", 30)):
        text = io.StringIO()
        pstats.Stats(profile, stream=text).strip_dirs().sort_stats(order).print_stats(lines)
        for line in text.getvalue().splitlines():
            if re.match(r"\s*[\d/]+\s+[\d.]+", line):
                say(f"  {order[:3]} {line.strip()}")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute("select count(*) as n from library.local_albums").fetchone()["n"] == ALBUMS
