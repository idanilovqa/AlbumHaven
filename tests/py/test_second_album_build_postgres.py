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


def _said(rows_of):
    """What one building says of each album: its row, its credits and how many songs it holds."""
    _artists, albums, featured, tracks, _files = rows_of
    said = defaultdict(dict)
    for row in albums:
        said[row["album_key"]]["album"] = {key: json.dumps(persistence._jsonb_compatible(value), sort_keys=True, default=str)
                                           for key, value in row.items()}
    for row in featured:
        said[row["album_key"]].setdefault("credits", []).append(
            json.dumps(persistence._jsonb_compatible(row), sort_keys=True, default=str))
    for row in tracks:
        said[row["album_key"]]["songs"] = said[row["album_key"]].get("songs", 0) + 1
    return said


@pytest.mark.skipif(os.environ.get("GITHUB_ACTIONS") != "true", reason="a measurement for GitHub runners")
def test_second_build(watcher_repair_inventory, monkeypatch, capsys):  # noqa: F811
    fixture = watcher_repair_inventory
    entries = _entries(fixture, ALBUMS)
    fixture.seed(*entries.values())
    spent, seen, lean = defaultdict(lambda: [0, 0.0]), [], []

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
        first, later = _said(seen[0]), {}
        for one in seen[1:]:
            later.update(_said(one))
        differ = Counter()
        for key in first.keys() | later.keys():
            one, other = first.get(key, {}), later.get(key, {})
            differ[f"credits {'same' if sorted(one.get('credits', [])) == sorted(other.get('credits', [])) else 'DIFFER'}"] += 1
            differ[f"songs {'same' if one.get('songs') == other.get('songs') else 'DIFFER'}"] += 1
            for column in one.get("album", {}).keys() | other.get("album", {}).keys():
                if one.get("album", {}).get(column) != other.get("album", {}).get(column):
                    differ[f"album column {column} DIFFERS"] += 1
        say(f"{name}: {len(first)} albums first, {len(later)} later: {dict(differ)}")
        example = next((key for key in first if first[key].get("album") != later.get(key, {}).get("album")), None)
        if example:
            one, other = (json.loads(said[example]["album"]["metadata"]) for said in (first, later))
            say(f"  metadata fields that differ: {sorted(key for key in one.keys() | other.keys() if one.get(key) != other.get(key))}")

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
