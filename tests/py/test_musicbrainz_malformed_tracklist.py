"""A MusicBrainz tracklist that lists a heading as a track (Delivery 2): its first track is titled
like the album, the other tracks have no lengths and are one per local file. (MusicBrainz may also
print every track's number as 1; the matcher counts tracks by their place, so that alone misleads
nothing.) The album is not "tracks differ" but "musicbrainz_tracklist_malformed": Discogs is
asked for it, and MusicBrainz is flagged as needing an update."""
from __future__ import annotations

from music_app.services.musicbrainz_release_identity import DIAGNOSTICS, _decision

MOVEMENTS = ["Intention", "Strike Four", "Embraced by Clouds"]


def _album():
    return {"id": 4, "title": "Romance of the Ether", "year": 2023, "tracks": [
        {"title": f"{name} (Romance of the Ether, Pt. {n})", "duration_seconds": 300, "track_number": n}
        for n, name in enumerate(MOVEMENTS, start=1)]}


def _evidence(tracks):
    return {"title": "exact", "group": {"id": "00000000-0000-4000-8000-0000000000f1", "title": "Romance of the Ether"},
            "signals": ["track_count", "tracks_differ", "year"], "level": None, "remote": {"tracks": tracks}}


def _heading_first(**heading):
    return [{"position": 1, "title": "Romance of the Ether", "length": 900_000, **heading}] + [
        {"position": n + 1, "title": f"{'I' * n}. {name}", "length": None} for n, name in enumerate(MOVEMENTS, start=1)]


def test_a_heading_listed_as_the_first_track_is_a_malformed_tracklist():
    decided = _decision(_album(), _evidence(_heading_first()))

    assert (decided["state"], decided["diagnostic"]) == ("unresolved", "musicbrainz_tracklist_malformed")
    assert "musicbrainz_tracklist_malformed" in DIAGNOSTICS


def test_a_tracklist_that_simply_differs_stays_tracks_differ():
    other = [{"position": n, "title": f"Another Song {n}", "length": 200_000} for n in range(1, 4)]
    # A first track titled like the album whose other tracks have lengths is a title track, not a heading.
    titled = [{"position": 1, "title": "Romance of the Ether", "length": 300_000}] + [
        {"position": n + 1, "title": name, "length": 300_000} for n, name in enumerate(MOVEMENTS, start=1)]

    assert _decision(_album(), _evidence(other))["diagnostic"] == "tracks_differ"
    assert _decision(_album(), _evidence(titled))["diagnostic"] == "tracks_differ"
