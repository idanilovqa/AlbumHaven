"""A measurement, not a check: what a save of a song whose file number the library does not hold costs, and whether
the next save of the same song costs it again. The same file runs on any version of the app."""
from __future__ import annotations

import statistics
import time
from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_edits_always_save_rows_postgres import (  # noqa: F401 (live fixture)
    _post_edit, _rows, edit_route,
)

# The real queue stores the number when a save ends, so nothing stands in for it.
pytestmark = pytest.mark.real_media_write_reservations

ROUNDS = 40
WAYS = ("numbered", "no-number", "next-save")


def _publish(route, path):
    from music_app.services.metadata import read_metadata_for_file
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    stat = Path(path).stat()
    entry = {**read_metadata_for_file(Path(path)), "path": path, "mtime": stat.st_mtime, "size": stat.st_size,
             "library_root_id": "rows-root", "library_root_category": "main_library", "exception_type": None}
    PostgresScanCacheAdapter(route.config, connect=isolatedPostgres._connect).persist_targeted_inventory_mutation(
        root_id="rows-root", active_file_entries={path: entry}, caller="reconciliation")


def _has_number(route, path):
    return _rows(route.setup_url, "select file_object_id from library.local_track_files where private_path = %s",
                 (path,))[0]["file_object_id"] is not None


def test_measure_when_a_missing_file_number_is_stored(edit_route, monkeypatch, capsys):  # noqa: F811
    from music_app.services.media_write_reservations import MediaWriteReservation

    route = edit_route
    first = next(iter(route.entries))
    release, released = MediaWriteReservation.release, []

    def timed_release(reservation):
        if reservation._released:
            return release(reservation)
        began = time.perf_counter()
        try:
            return release(reservation)
        finally:
            released.append((time.perf_counter() - began) * 1000)

    monkeypatch.setattr(MediaWriteReservation, "release", timed_release)
    saved, stored = {way: [] for way in WAYS}, {way: [] for way in WAYS}
    for turn in range(ROUNDS + 2):
        # The next save always follows the one without a number; the ordinary one goes first or last in turn.
        for way in (("numbered", "no-number", "next-save") if turn % 2 else ("no-number", "next-save", "numbered")):
            if way != "next-save":
                _publish(route, first)
            if way == "no-number":
                _rows(route.setup_url, "update library.local_track_files set file_volume_id = null, "
                                       "file_object_id = null where private_path = %s", (first,))
            assert _has_number(route, first) is (way != "no-number"), way
            del released[:]
            status, payload, seconds = _post_edit(route, {first: {"genre": f"Genre {turn} {way}"}})
            assert status == 200 and payload.get("ok") is True, (way, status, payload)
            assert _has_number(route, first) and len(released) == 1, (way, released)
            if turn >= 2:  # the first turns warm the connections and caches
                saved[way].append(seconds * 1000)
                stored[way].append(released[0])
    with capsys.disabled():
        for way in WAYS:
            spread = statistics.quantiles(saved[way], n=4)
            pairs = statistics.median(b - a for a, b in zip(saved["numbered"], saved[way]))
            print(f"\n[number-stored] save {way} rounds={ROUNDS} middle={statistics.median(saved[way]):.2f}ms "
                  f"against-numbered={pairs:+.2f}ms quarter-spread={spread[2] - spread[0]:.2f} "
                  f"release={statistics.median(stored[way]):.2f}ms", flush=True)
