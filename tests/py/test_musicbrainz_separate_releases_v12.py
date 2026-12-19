"""An album found only inside a release of twice its songs or more (a box set, an anthology, two albums joined
in one) is that release's part only when no release of its own fits (matcher 12). Hand-built answers; nothing
calls MusicBrainz.
"""
from __future__ import annotations

from music_app.services.musicbrainz_release_identity import _separate_releases

ARTIST = "artist-harbour-lights"
TITLES = ["Iron Shore", "Slow Lantern", "Four Hundred Miles", "Stop The Tide", "Ember Date", "Stir The Coals",
          "Kinked Road", "No More Rain", "Midnight Rovers"]
SECONDS = [254, 174, 166, 236, 238, 334, 219, 240, 308]


def _album():
    return {"id": 7, "title": "Strike A Light [Deluxe Edition] (Disc 2)", "year": "2001",
            "tracks": [{"title": title, "duration_seconds": seconds, "track_number": number, "disc_number": None}
                       for number, (title, seconds) in enumerate(zip(TITLES, SECONDS), start=1)]}


def _tracks(titles, seconds):
    return [{"title": title, "length": length * 1000, "position": number}
            for number, (title, length) in enumerate(zip(titles, seconds), start=1)]


class _Answers:
    """The album's own 9-track release found by a credit search for its bare title."""
    remaining = 100

    def __init__(self):
        self.searched = []

    def call(self, method, *args, **kwargs):
        if method == "search_releases":
            self.searched.append(args[0])
            if args[0] != "Strike A Light":
                return {"classification": "not_found", "releases": []}
            return {"classification": "complete", "releases": [
                {"id": "rel-own", "title": "Strike a Light", "date": "1973", "track_count": 9,
                 "release_group_id": "grp-own", "release_group_title": "Strike a Light",
                 "credits": [{"name": "Harbour Lights", "artist_mbid": ARTIST, "artist_name": "Harbour Lights"}]}]}
        if method == "lookup_release_tracklist":
            assert args[0] == "rel-own"
            return {"classification": "complete", "release": {
                "id": "rel-own", "release_group_id": "grp-own", "title": "Strike a Light",
                "artist_credit": [{"artist_mbid": ARTIST, "name": "Harbour Lights"}],
                "media": [{"position": 1, "format": "CD", "tracks": _tracks(TITLES, SECONDS)}]}}
        raise AssertionError(method)


def _box_result():
    return {"local_album_id": 7, "local_title": "Strike A Light [Deluxe Edition] (Disc 2)", "state": "release",
            "release_group_mbid": "grp-box", "release_mbid": "rel-box", "disc_position": None, "diagnostic": None,
            "signals": ["durations", "incomplete", "partial_copy", "track_list"]}


def test_an_album_found_only_inside_a_box_set_takes_its_own_release_when_one_fits():
    album, mirror, releases = _album(), _Answers(), {}
    evidence = {"remote": {"tracks": _tracks([f"Box Song {n}" for n in range(109)] + TITLES, [200] * 109 + SECONDS)}}
    results = [_box_result()]
    _separate_releases([album], [evidence], results, "Harbour Lights", ARTIST, mirror, releases, searches=1)
    assert (results[0]["state"], results[0]["release_mbid"]) == ("release", "rel-own")
    assert results[0]["local_title"] == album["title"]
    assert {"track_count", "track_list"} <= set(results[0]["signals"])
    assert "incomplete" not in results[0]["signals"]
    assert "rel-own" in releases
    assert "Strike A Light" in mirror.searched


def test_an_incomplete_copy_of_a_release_of_about_its_own_size_is_left_alone():
    album, mirror = _album(), _Answers()
    evidence = {"remote": {"tracks": _tracks(TITLES + ["Bonus One", "Bonus Two"], SECONDS + [200, 200])}}
    results = [_box_result()]
    _separate_releases([album], [evidence], results, "Harbour Lights", ARTIST, mirror, {}, searches=1)
    assert results[0]["release_mbid"] == "rel-box"
    assert mirror.searched == []


def _box_media(fourth_title):
    return [{"position": position, "format": "CD", "title": title, "tracks": []}
            for position, title in enumerate(["Harbour Tales: The First Voyage", "Harbour Tales: Second Tide",
                                              "Harbour Tales: Last Light", fourth_title], start=1)]


def _album_title_row(disc_position, media):
    from music_app.services.musicbrainz_correction_kinds import compare_album
    rows = compare_album({"title": "Harbour Tales Treasures Collection CD4", "artist_name": "Ada North",
                          "release_title": "Harbour Tales: Treasures Collection", "media": media,
                          "disc_position": disc_position, "tracks": [], "pairing": None})["rows"]
    return next(row["proposed_value"] for row in rows if row["field"] == "album")


def test_an_album_that_is_one_disc_of_a_box_is_proposed_that_discs_own_title():
    assert _album_title_row(4, _box_media("Harbour Tales: Remixed & Unreleased")) == "Harbour Tales: Remixed & Unreleased"


def test_a_disc_with_no_title_of_its_own_proposes_the_release_title():
    assert _album_title_row(4, _box_media("CD 4")) == "Harbour Tales: Treasures Collection"
    assert _album_title_row(None, _box_media("Harbour Tales: Remixed & Unreleased")) == "Harbour Tales: Treasures Collection"
