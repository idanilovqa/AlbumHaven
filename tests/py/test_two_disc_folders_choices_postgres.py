"""Trial only, never merged: an album whose two disc folders name two years, and whose folders a first scan stored in
different batches. What does the user see of it, and do the choices made for it stay at the next Full Rescan?"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.py import test_album_choices_after_scan_postgres as choices
from tests.py.test_isolated_postgres_live import _finish_live_reconciliation, watcher_repair_inventory  # noqa: F401


def _publish(fixture, *batches):
    for songs in batches:
        brought = {path: dict(entry) for path, entry in songs.items()}
        fixture.adapter.persist_targeted_inventory_mutation(
            root_id="repair-main", active_file_entries=brought, rebase_under_lock=lambda _latest, one=brought: one,
            caller="scan_batch")
    _finish_live_reconciliation(fixture.config)


@pytest.mark.parametrize("rescan", ["folders in one batch", "folders in two batches"])
@pytest.mark.parametrize("first", ["folders in one batch", "folders in two batches"])
def test_live_choices_of_an_album_in_two_disc_folders(watcher_repair_inventory, capsys, first, rescan):  # noqa: F811
    fixture = watcher_repair_inventory
    fixture.config["IMAGE_EXTENSIONS"] = {".jpg"}
    discs = []
    for disc, year in ((1, 2001), (2, 2002)):
        songs = [{**fixture.entry(f"Artist 00/{choices.ALBUM}/CD{disc}/{number:02d}.flac"), "album": choices.ALBUM,
                  "album_artist": "Artist 00", "artist": "Artist 00", "title": f"Song {disc}-{number}",
                  "track_number": number, "disc_number": disc, "year": year} for number in (1, 2, 3)]
        discs.append({song["path"]: song for song in songs})
    whole = {**discs[0], **discs[1]}
    steps = {}

    def look(name):
        steps[name] = {f"CD{disc}": choices._on_screen(fixture, next(iter(songs)))
                       for disc, songs in enumerate(discs, start=1)}
        steps[name]["rows"] = choices._rows(
            fixture, "select albums.id, albums.album_key, albums.release_year, count(tracks.id) as songs"
                     " from library.local_albums albums left join library.local_tracks tracks"
                     " on tracks.album_id = albums.id where albums.title = %s group by albums.id order by 1",
            (choices.ALBUM,))

    def batches(way):
        return [whole] if way == "folders in one batch" else discs

    _publish(fixture, *batches(first))
    look("after the first scan")
    choices._choose(fixture, Path(next(iter(discs[0]))).parent)
    look("chosen")
    _publish(fixture, *batches(rescan))
    look("after the rescan's batches")
    choices._whole(fixture, whole)
    look("after the rescan's end")

    with capsys.disabled():
        for name, step in steps.items():
            print(f"[two-discs] first {first}, rescan {rescan}, {name}: {json.dumps(step, default=str)}", flush=True)
    for disc in ("CD1", "CD2"):
        assert steps["after the rescan's end"][disc]["choices"] == steps["chosen"][disc]["choices"]
