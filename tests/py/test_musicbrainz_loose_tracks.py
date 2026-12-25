"""What is certain for one loose track, given that a title and a length alone can fit many releases.

``decide_loose_track`` answers a state ("certain", "review" or "none") with the title and the album to write, each
None when it stays as it is. It gets the recordings of the artist with the track's title, or, when the file names an
album, that album's editions. It reads nothing itself.
"""
from __future__ import annotations

import pytest

ALBUM, SINGLE, COLLECTION = ({"id": f"group-{kind}-{secondary}", "type": kind, "secondary_types": secondary}
                             for kind, secondary in (("Album", ()), ("Single", ()), ("Album", ("Compilation",))))


def _decide(track, **evidence):
    from music_app.services.musicbrainz_loose_tracks import decide_loose_track

    decision = decide_loose_track(track, **evidence)
    return decision["state"], decision["title"], decision["album"]


def _track(title="Harbour Glass", seconds=200, album=""):
    return {"title": title, "artist": "Copper Tide", "album": album, "duration_seconds": seconds}


def _on(title, group, status="Official"):
    return {"title": title, "status": status, "release_group": {**group, "title": title}}


def _recording(title="Harbour Glass", seconds=200, releases=(_on("Salt Roads", ALBUM),)):
    return {"title": title, "length": seconds * 1000 if seconds else None, "releases": list(releases)}


def _edition(*songs):
    return {"title": "Salt Roads", "tracks": [{"title": title, "length": seconds * 1000} for title, seconds in songs]}


# -- no album tag: the artist's recording ------------------------------------------------------------------------------
def test_a_misspelt_title_is_corrected_and_the_one_album_filled():
    assert _decide(_track("Harbuor Glass"), recordings=[_recording()]) == ("certain", "Harbour Glass", "Salt Roads")


def test_a_right_title_only_gets_its_album():
    assert _decide(_track(), recordings=[_recording()]) == ("certain", None, "Salt Roads")


def test_a_song_on_two_albums_gets_no_album_but_keeps_its_title_correction():
    recording = _recording(releases=(_on("Salt Roads", ALBUM), _on("Second Tide", {**ALBUM, "id": "another"})))
    assert _decide(_track("Harbuor Glass"), recordings=[recording]) == ("certain", "Harbour Glass", None)


def test_the_album_is_taken_before_a_single_and_a_compilation():
    recording = _recording(releases=(_on("Harbour Glass", SINGLE), _on("Best of Tides", COLLECTION),
                                     _on("Salt Roads", ALBUM)))
    assert _decide(_track(), recordings=[recording])[2] == "Salt Roads"


def test_a_song_only_on_a_single_gets_the_single():
    assert _decide(_track(), recordings=[_recording(releases=(_on("Harbour Glass", SINGLE),))])[2] == "Harbour Glass"


@pytest.mark.parametrize("release", [_on("Best of Tides", COLLECTION), _on("Salt Roads", ALBUM, "Bootleg")])
def test_a_compilation_or_a_bootleg_is_never_filled(release):
    assert _decide(_track(), recordings=[_recording(releases=(release,))])[2] is None


def test_recordings_spelled_differently_correct_no_title():
    recordings = [_recording("Harbour Glass"), _recording("Harbour Glasz")]
    assert _decide(_track("Harbuor Glass"), recordings=recordings)[1] is None


@pytest.mark.parametrize(("seconds", "state"), [(203, "certain"), (210, "review"), (215, "review"), (216, "none"),
                                                (0, "none")])
def test_the_length_decides_how_sure_the_title_is(seconds, state):
    assert _decide(_track(seconds=seconds), recordings=[_recording()])[0] == state


@pytest.mark.parametrize(("local", "remote"), [("Harbour Glass", "Harbour Glass (live)"),
                                               ("Harbour Glass (live)", "Harbour Glass"),
                                               ("Harbour Glass", "Harbour Glass (instrumental)")])
def test_another_version_is_another_song(local, remote):
    assert _decide(_track(local), recordings=[_recording(remote)]) == ("none", None, None)


def test_another_title_of_the_same_length_is_no_match():
    assert _decide(_track("Low Water"), recordings=[_recording()]) == ("none", None, None)


# -- an album tag: that album's track ----------------------------------------------------------------------------------
def test_a_track_of_its_named_album_gets_the_albums_spelling():
    editions = [_edition(("First Light", 180), ("Harbour Glass", 200)), _edition(("Harbour Glass", 201))]
    assert _decide(_track("Harbuor Glass", album="Salt Roads"), editions=editions) == ("certain", "Harbour Glass", None)


def test_editions_spelling_the_song_differently_correct_no_title():
    editions = [_edition(("Harbour Glass", 200)), _edition(("Harbour Glasz", 200))]
    assert _decide(_track("Harbuor Glass", album="Salt Roads"), editions=editions)[1] is None


def test_two_songs_of_one_edition_that_both_fit_decide_nothing():
    editions = [_edition(("Harbour Glass", 200), ("Harbour Glass", 201))]
    assert _decide(_track("Harbuor Glass", album="Salt Roads"), editions=editions) == ("none", None, None)


def test_a_named_album_without_the_song_decides_nothing():
    assert _decide(_track(album="Salt Roads"), editions=[_edition(("Low Water", 200))]) == ("none", None, None)


# -- the search keeps what the decision needs --------------------------------------------------------------------------
def test_a_recording_search_keeps_lengths_and_what_its_releases_are(monkeypatch):
    from music_app.services.musicbrainz_client import MusicBrainzClient

    group = "11111111-1111-4111-8111-111111111111"
    client = MusicBrainzClient.__new__(MusicBrainzClient)
    client.base_url, client.user_agent = "http://mirror.test/ws/2", "test"
    client.get_json = lambda url, agent: ({"recordings": [{
        "id": "22222222-2222-4222-8222-222222222222", "title": "Harbour Glass", "length": 200000,
        "artist-credit": [{"artist": {"id": "33333333-3333-4333-8333-333333333333", "name": "Copper Tide"}}],
        "releases": [{"id": "44444444-4444-4444-8444-444444444444", "title": "Salt Roads", "status": "Official",
                      "release-group": {"id": group, "title": "Salt Roads", "primary-type": "Album",
                                        "secondary-types": ["Live"]}}]}]}, {})

    found = client.search_recordings("Harbour Glass", ["33333333-3333-4333-8333-333333333333"])["recordings"][0]

    assert found.get("length") == 200000
    assert found.get("releases") == [{"title": "Salt Roads", "status": "Official", "release_group": {
        "id": group, "title": "Salt Roads", "type": "Album", "secondary_types": ["Live"]}}]
