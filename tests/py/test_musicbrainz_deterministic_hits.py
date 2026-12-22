"""The same answers give the same decision on every run: releases found by track titles in equal
numbers are looked up in MusicBrainz's own order, whatever the process's string hash seed."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RELEASES = [f"7c1d0e2a-4b5f-4a6e-9d70-00000090035{n}" for n in range(1, 7)]

_SCENARIO = """
import json, sys
from music_app.services.musicbrainz_enrichment import _release_by_track_titles

releases = json.loads(sys.argv[1])
looked_up = []

class Mirror:
    def call(self, method, *args, **kwargs):
        if method == "search_recordings":
            return {"classification": "complete",
                    "recordings": [{"id": None, "title": args[0], "artist_names": [], "release_mbids": releases}]}
        if method == "lookup_release_tracklist":
            looked_up.append(args[0])
            return {"classification": "complete", "release": {"id": args[0], "media": []}}
        raise AssertionError(method)

album = {"title": "Harbour Lamps", "tracks": [
    {"title": title, "track_number": number, "duration_seconds": 200}
    for number, title in enumerate(["Copper Tide", "Willow Stair", "North Lantern Road"], start=1)]}
evidence = {"title": None, "level": None, "signals": set()}
_release_by_track_titles(album, evidence, "3a9e0c71-2f4d-4b8a-9c11-000000900350", None, ("Fen Arbour",), Mirror())
print(json.dumps(looked_up))
"""


def _looked_up(seed: int) -> list[str]:
    env = {**os.environ, "PYTHONHASHSEED": str(seed), "PYTHONPATH": str(ROOT), "PYTHONUTF8": "1"}
    done = subprocess.run([sys.executable, "-c", _SCENARIO, json.dumps(RELEASES)], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=120, check=True)
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_releases_found_alike_are_looked_up_in_musicbrainzs_order_on_every_run():
    # Every searched title finds the same six releases: each counts alike, so MusicBrainz's order decides
    # which few are compared, on every run and under every hash seed.
    runs = {seed: _looked_up(seed) for seed in (0, 1, 2, 3, 5, 11)}
    assert all(order == RELEASES[:2] for order in runs.values()), runs
