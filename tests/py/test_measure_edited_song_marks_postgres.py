"""A measurement, not a check: what the mark of each song's file and the look at each file before a save cost.

Album Details and a save, for an album of one song and of 24, in one process: with and without them, in turn.
"""
from __future__ import annotations

import statistics
from pathlib import Path
import time

import pytest

from tests.py.asgi_testing import run_asgi_request
from tests.py.test_edits_always_save_rows_postgres import (  # noqa: F401 (live fixture)
    ALBUM, ARTIST, _post_edit, _rows, _write_mp3, edit_route,
)
from tests.py.test_queued_tag_save_of_renamed_songs_postgres import _nine_seconds, _publish, _shown_tracks

# The real queue and the check at the write are part of what a save costs, so nothing stands in for them.
pytestmark = pytest.mark.real_media_write_reservations

ROUNDS = 30


def _say(shown, what, songs, times):
    middle = {way: statistics.median(values) for way, values in times.items()}
    spread = {way: statistics.quantiles(values, n=4) for way, values in times.items()}
    pairs = statistics.median(b - a for a, b in zip(times["without"], times["with"]))
    with shown.disabled():  # past the capture, so that a passing run's log holds the lines
        print(f"[song-marks] {what} songs={songs} rounds={ROUNDS} without={middle['without']:.2f}ms "
              f"with={middle['with']:.2f}ms difference-of-pairs={pairs:+.2f}ms "
              f"quarter-spread without={spread['without'][2] - spread['without'][0]:.2f} "
              f"with={spread['with'][2] - spread['with'][0]:.2f}", flush=True)


@pytest.mark.parametrize("songs", (1, 24))
def test_measure_what_the_marks_and_the_check_cost(edit_route, monkeypatch, capsys, songs):  # noqa: F811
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
                            check if on else lambda *_args, **_options: ({}, [], []))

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
            if turn >= 2:  # the first turns warm the connections and caches
                opened[way].append(elapsed)
                saved[way].append(seconds * 1000)
    _say(capsys, "album-details", len(route.entries), opened)
    _say(capsys, "save", len(paths), saved)



WAYS = ("numbered", "no-number", "no-number-unchecked", "by-its-tags")


def test_measure_a_save_that_goes_by_the_files_tags(edit_route, monkeypatch, capsys, tmp_path):  # noqa: F811
    """One song, saved in turn in three states of the library: known by its file number; known by path alone with
    its real length stored, with and without the check before the write; known by path alone with a wrong length
    stored, so that the file's own tags decide."""
    from music_app.services import edit_workflows, save_tasks

    monkeypatch.setenv("ALBUM_HAVEN_AUTH_HMAC_SECRET", "a made-up key of a test, long enough to sign with")
    route = edit_route
    first = next(iter(route.entries))
    _write_mp3(_nine_seconds(tmp_path), Path(first), title=route.entries[first]["title"], number=1)
    _publish(route, *route.entries)
    asked = []
    monkeypatch.setattr(save_tasks, "_media_write_reconcile", asked.append)
    check = edit_workflows.check_edited_songs

    def prepare(way):
        monkeypatch.setattr(edit_workflows, "check_edited_songs",
                            (lambda *_args, **_options: ({}, [], [])) if way == "no-number-unchecked" else check)
        _publish(route, first)  # stands for the read of the file: stores its number and its real length
        if way != "numbered":
            _rows(route.setup_url, "update library.local_track_files set file_volume_id = null, "
                                   "file_object_id = null where private_path = %s", (first,))
        if way == "by-its-tags":
            _rows(route.setup_url, "update library.local_tracks set duration_seconds = 90 where id = "
                                   "(select track_id from library.local_track_files where private_path = %s)",
                  (first,))
        page = _shown_tracks(route)
        shown = next(track for track in page if track["file_name"] == Path(first).name)
        assert bool(shown.get("file_mark")) and round(float(shown["duration_seconds"])) == (
            90 if way == "by-its-tags" else 9), (way, shown)
        return page, shown

    saved = {way: [] for way in WAYS}
    for turn in range(ROUNDS + 2):
        for step in range(len(WAYS)):
            way = WAYS[(turn + step) % len(WAYS)]
            page, shown = prepare(way)
            del asked[:]
            status, payload, seconds = _post_edit(route, {shown["path"]: {"genre": f"Genre {turn} {way}"}}, tracks=page)
            assert status == 200 and payload.get("ok") is True, (way, status, payload)
            assert bool(asked) == (way == "by-its-tags"), (way, asked)
            if turn >= 2:  # the first turns warm the connections and caches
                saved[way].append(seconds * 1000)
    with capsys.disabled():
        for way in WAYS:
            spread = statistics.quantiles(saved[way], n=4)
            pairs = statistics.median(b - a for a, b in zip(saved["numbered"], saved[way]))
            print(f"[song-marks] save {way} rounds={ROUNDS} middle={statistics.median(saved[way]):.2f}ms "
                  f"against-numbered={pairs:+.2f}ms quarter-spread={spread[2] - spread[0]:.2f}",
                  flush=True)
