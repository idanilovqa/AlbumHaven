"""A release that has a song several times: the file is compared with the one closest in length, so the same files and
release give the same answer at every start of the program (Python orders a set of texts otherwise at each)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from music_app.services.musicbrainz_evidence import album_signals

ROOT = Path(__file__).resolve().parents[2]
SONGS = (("Copper Tide (Reprise)", 95), ("Willow Stair (Reprise)", 120), ("North Lantern Road (Reprise)", 150),
         ("Slow Ember (Reprise)", 80))
OTHERS = tuple((f"Glass Weir {word}", 200 + 9 * number) for number, word in enumerate(("One", "Two", "Three", "Four", "Five", "Six")))


def _case(factor=1.0, *, other=60, one_title=False, twice=len(SONGS)):
    """Four reprises of a longer release, in another order; it has the first ``twice`` songs too, ``other`` seconds longer."""
    files = [{"title": title, "duration_seconds": seconds * factor, "track_number": number, "disc_number": 1}
             for number, (title, seconds) in enumerate((SONGS[2], SONGS[0], SONGS[3], SONGS[1]), 1)]
    longer = [(title if one_title else title.replace(" (Reprise)", ""), seconds + other) for title, seconds in SONGS[:twice]]
    return {"title": "Harbour", "tracks": files}, {
        "title": "Harbour", "tracks": [{"title": title, "length": seconds * 1000} for title, seconds in (*SONGS, *OTHERS, *longer)]}


CASES = {"two titles of a song": _case(), "one song twice": _case(twice=1), "one title twice": _case(one_title=True),
         "at another speed": _case(1.04), "at another speed, one title twice": _case(1.04, one_title=True)}


@pytest.mark.parametrize("name", CASES)
def test_a_repeated_song_is_compared_with_the_one_closest_in_length(name):
    signals = album_signals(*CASES[name])
    assert "durations" in signals and ("speed_shifted" in signals) == name.startswith("at another speed")


def test_no_answer_depends_on_the_start_of_the_program():
    script = ("import json, sys\nfrom music_app.services.musicbrainz_evidence import album_signals\n"
              "print(json.dumps([sorted(album_signals(*case)) for case in json.load(sys.stdin)]))")
    answers = {subprocess.run([sys.executable, "-c", script], input=json.dumps(list(CASES.values())), text=True, capture_output=True,
                              check=True, cwd=ROOT, env={**os.environ, "PYTHONHASHSEED": str(seed)}).stdout for seed in range(6)}
    assert len(answers) == 1
