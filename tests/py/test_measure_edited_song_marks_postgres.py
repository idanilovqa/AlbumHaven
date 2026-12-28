"""A measurement, not a check: what the mark of each song's file and the look at each file before a save cost.

Album Details and a save, for an album of one song and of 24, in one process: with and without them, in turn.
"""
from __future__ import annotations

import statistics
import sys
import time

import pytest

from tests.py.asgi_testing import run_asgi_request
from tests.py.test_edits_always_save_rows_postgres import (  # noqa: F401 (live fixture)
    ALBUM, ARTIST, _post_edit, _rows, _write_mp3, edit_route,
)
from tests.py.test_queued_tag_save_of_renamed_songs_postgres import _publish, _shown_tracks

ROUNDS = 30


def _say(what, songs, times):
    middle = {way: statistics.median(values) for way, values in times.items()}
    spread = {way: statistics.quantiles(values, n=4) for way, values in times.items()}
    pairs = statistics.median(b - a for a, b in zip(times["without"], times["with"]))
    print(f"[song-marks] {what} songs={songs} rounds={ROUNDS} without={middle['without']:.2f}ms "
          f"with={middle['with']:.2f}ms difference-of-pairs={pairs:+.2f}ms "
          f"quarter-spread without={spread['without'][2] - spread['without'][0]:.2f} "
          f"with={spread['with'][2] - spread['with'][0]:.2f}", file=sys.__stderr__, flush=True)


@pytest.mark.parametrize("songs", (1, 24))
def test_measure_what_the_marks_and_the_check_cost(edit_route, monkeypatch, songs):  # noqa: F811
    from music_app.services import edit_workflows, library_browse_postgres

    monkeypatch.setenv("ALBUM_HAVEN_AUTH_HMAC_SECRET", "a made-up key of a test, long enough to sign with")
    route = edit_route
    if songs == 1:
        first = next(iter(route.entries))
        paths = [first]
    else:
        for number in range(4, songs + 1):
            path = route.music_dir / ARTIST / ALBUM / f"{number:02d} Song.mp3"
            route.entries[str(path)] = _write_mp3(route.base_audio, path, title=f"Song {number}", number=number)
        paths = list(route.entries)
    _publish(route, *route.entries)
    mark, check = library_browse_postgres.shown_file_mark, edit_workflows.check_edited_songs
    page = _shown_tracks(route)
    assert all(track.get("file_mark") for track in page), "the page shows no marks, so nothing is measured"

    def use(way):
        on = way == "with"
        monkeypatch.setattr(library_browse_postgres, "shown_file_mark", mark if on else lambda _row, _path: {})
        monkeypatch.setattr(edit_workflows, "check_edited_songs",
                            check if on else lambda *_args, **_options: ({}, []))

    opened, saved = {"without": [], "with": []}, {"without": [], "with": []}
    for turn in range(ROUNDS + 2):
        for way in (("without", "with") if turn % 2 else ("with", "without")):
            use(way)
            began = time.perf_counter()
            status, _headers, _body = run_asgi_request(
                route.app, "GET", "/album-details", query={"album_id": route.album["id"]})
            elapsed = (time.perf_counter() - began) * 1000
            assert status == 200
            updates = {path: {"genre": f"Genre {turn} {way}"} for path in paths}
            status, payload, seconds = _post_edit(route, updates, tracks=page)
            assert status == 200 and payload.get("ok") is True, (status, payload)
            _wait_until_finished(route)
            if turn >= 2:  # the first turns warm the connections and caches
                opened[way].append(elapsed)
                saved[way].append(seconds * 1000)
    _say("album-details", len(route.entries), opened)
    _say("save", len(paths), saved)


def _wait_until_finished(route):
    deadline = time.monotonic() + 30
    while _rows(route.setup_url, "select 1 from library.media_write_reservations limit 1"):
        assert time.monotonic() < deadline, "the save did not finish"
        time.sleep(0.01)
