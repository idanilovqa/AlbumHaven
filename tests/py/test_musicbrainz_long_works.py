"""Two long works (each ten minutes or more) whose lengths are a release's, track for track within 1%, under
the release's own title, are that release, whatever their titles (matcher 12). Names invented."""
from __future__ import annotations

from music_app.services.musicbrainz_evidence import album_level, album_signals
from music_app.services.musicbrainz_release_identity import _decision

GROUP, RELEASE = "10e90000-0000-4000-8000-000000000001", "10e90000-0000-4000-8000-0000000000a1"
REMOTE = [("Part I (Seedlings)", 1185), ("Part II (The Old Grove)", 1179)]


def _album(lengths, title="Orchard Part I & II"):
    names = ["Seedlings - The Old Grove", "Harvest Wind - Bare Branches"]
    return {"id": 900002, "title": title, "year": 1990,
            "tracks": [{"id": number, "title": name, "duration_seconds": float(seconds), "track_number": number}
                       for number, (name, seconds) in enumerate(zip(names, lengths), 1)]}


def _decide(album, title="exact"):
    remote = {"first_release_date": "1990", "track_count": len(REMOTE),
              "tracks": [{"title": name, "length": seconds * 1000} for name, seconds in REMOTE]}
    signals = album_signals(album, remote)
    evidence = {"title": title, "group": {"id": GROUP, "title": "Orchard Part I & II"}, "signals": sorted(signals),
                "level": album_level(title, signals), "release_id": RELEASE, "disc": None}
    return signals, _decision(album, evidence)


def test_two_long_works_of_the_releases_lengths_under_its_title_are_that_release():
    signals, decision = _decide(_album([1185, 1180]))
    assert "long_works_in_place" in signals
    assert (decision["state"], decision["release_mbid"]) == ("release", RELEASE)


def test_lengths_off_by_more_than_one_percent_short_tracks_or_a_near_title_decide_nothing():
    assert _decide(_album([1185, 1150]))[1]["state"] == "unresolved"
    short = _album([1185, 1179])
    short["tracks"][1]["duration_seconds"] = 300.0
    assert _decide(short)[1]["state"] == "unresolved"
    assert _decide(_album([1185, 1180]), title="fuzzy")[1]["state"] == "unresolved"
