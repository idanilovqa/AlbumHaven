"""A credit search for a work many artists recorded (one title, a release per conductor and orchestra) spends
its requests on the releases that name the artist: other credits' aliases are asked only when none does
(matcher 12). Names invented."""
from __future__ import annotations

from music_app.services.musicbrainz_release_identity import _credited_release

OWN = "00000000-0000-4000-8000-00000000a001"
TITLE = "Orrin: Harbour Suites Nos. 1 & 2"
TRACKS = [("Harbour Suite No. 1: I. Dawn", 300.0), ("Harbour Suite No. 1: II. Tide", 280.0),
          ("Harbour Suite No. 2: I. Dusk", 310.0), ("Harbour Suite No. 2: II. Night", 290.0)]


def _release(index, credits):
    return {"id": f"00000000-0000-4000-8000-0000000b{index:04d}", "title": TITLE, "date": "1990",
            "track_count": 4, "release_group_id": f"00000000-0000-4000-8000-0000000c{index:04d}",
            "release_group_title": TITLE,
            "credits": [{"name": name, "artist_mbid": mbid, "artist_name": name} for name, mbid in credits]}


class _Mirror:
    def __init__(self, releases):
        self.releases, self.calls = releases, []

    def call(self, method, *args, **_kwargs):
        self.calls.append(method)
        if method == "search_releases":
            return {"classification": "complete", "releases": self.releases}
        if method == "lookup_artist":
            return {"classification": "matched", "artist": {"aliases": []}}
        if method == "lookup_release_tracklist":
            release = next(item for item in self.releases if item["id"] == args[0])
            return {"classification": "complete", "release": {
                **release, "artist_credit": release["credits"],
                "media": [{"position": 1, "tracks": [{"title": title, "length_seconds": length, "position": number}
                                                     for number, (title, length) in enumerate(TRACKS, 1)]}]}}
        return {"classification": "complete"}


def _album():
    return {"id": 1, "title": TITLE, "tracks": [{"title": title, "duration_seconds": length, "track_number": number}
                                               for number, (title, length) in enumerate(TRACKS, 1)]}


def test_other_conductors_releases_of_the_work_are_not_each_looked_up():
    others = [_release(index, [("Orrin", f"00000000-0000-4000-8000-0000000d{index:04d}"),
                               (f"Conductor {index}", f"00000000-0000-4000-8000-0000000e{index:04d}"),
                               (f"Orchestra {index}", f"00000000-0000-4000-8000-0000000f{index:04d}")])
              for index in range(1, 9)]
    own = _release(99, [("Orrin", "00000000-0000-4000-8000-0000000d0001"), ("Ada Vale", OWN),
                        ("Harbour Philharmonic", "00000000-0000-4000-8000-0000000a0002")])
    mirror = _Mirror([*others, own])
    found, release = _credited_release(_album(), "Ada Vale, Harbour Philharmonic", mirror)
    assert (found["state"], release["id"]) == ("release", own["id"])
    assert "lookup_artist" not in mirror.calls


def test_with_no_release_naming_the_artist_aliases_are_still_asked():
    others = [_release(index, [(f"Conductor {index}", f"00000000-0000-4000-8000-0000000e{index:04d}")])
              for index in range(1, 3)]
    mirror = _Mirror(others)
    _credited_release(_album(), "Ada Vale, Harbour Philharmonic", mirror)
    assert mirror.calls.count("lookup_artist") == 2
