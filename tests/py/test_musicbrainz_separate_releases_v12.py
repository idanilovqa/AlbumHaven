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


def _album_title_row(disc_position, media, *, title="CD 4", other_discs_local=False):
    from music_app.services.musicbrainz_correction_kinds import compare_album
    rows = compare_album({"title": title, "artist_name": "Ada North",
                          "release_title": "Harbour Tales: Treasures Collection", "media": media,
                          "disc_position": disc_position, "other_discs_local": other_discs_local,
                          "tracks": [], "pairing": None})["rows"]
    return next(row["proposed_value"] for row in rows if row["field"] == "album")


def test_an_album_that_is_one_disc_of_a_box_is_proposed_that_discs_own_title():
    assert _album_title_row(4, _box_media("Harbour Tales: Remixed & Unreleased")) == "Harbour Tales: Remixed & Unreleased"


def test_an_album_titled_as_the_box_with_a_disc_number_keeps_the_boxs_title():
    # The disc's title is then the disc's name alone (disc_album_title).
    assert _album_title_row(4, _box_media("Harbour Tales: Remixed & Unreleased"),
                            title="Harbour Tales Treasures Collection CD4") == "Harbour Tales: Treasures Collection"


def test_a_disc_with_no_title_of_its_own_proposes_the_release_title():
    assert _album_title_row(4, _box_media("CD 4")) == "Harbour Tales: Treasures Collection"
    assert _album_title_row(None, _box_media("Harbour Tales: Remixed & Unreleased")) == "Harbour Tales: Treasures Collection"


def _decided(album_id, title, signals):
    return {"local_album_id": album_id, "local_title": title, "state": "release", "release_group_mbid": "grp-wall",
            "release_mbid": "rel-wall-1994", "disc_position": None, "diagnostic": None, "signals": signals}


def test_an_earlier_album_is_no_partial_copy_of_a_later_release_another_album_already_is():
    """The 1991 original and the 1994 re-recording, whose reissue carries four 1991 songs as bonus tracks."""
    from music_app.services.musicbrainz_release_identity import _earlier_partial_copies
    albums = [{"id": 1, "title": "The Wall Of Rain", "year": "1991"}, {"id": 2, "title": "The Wall Of Rain", "year": "1994"}]
    evidences = [{"group": {"id": "grp-wall"}, "remote": {"first_release_date": "1994"}}] * 2
    results = [_decided(1, "The Wall Of Rain", ["durations", "incomplete", "partial_copy", "track_list"]),
               _decided(2, "The Wall Of Rain", ["durations", "track_count", "track_list", "year"])]
    _earlier_partial_copies(albums, evidences, results)
    assert (results[0]["state"], results[0]["release_mbid"], results[0]["diagnostic"]) == ("unresolved", None,
                                                                                            "tracks_differ")
    assert results[1]["release_mbid"] == "rel-wall-1994"


def test_a_partial_copy_keeps_its_release_when_its_year_is_the_releases_or_no_other_album_has_it():
    from music_app.services.musicbrainz_release_identity import _earlier_partial_copies
    partial = ["durations", "incomplete", "partial_copy", "track_list"]
    full = ["durations", "track_count", "track_list", "year"]
    for year, other in (("1994", full), ("1991", ["title_only"])):
        albums = [{"id": 1, "title": "The Wall Of Rain", "year": year}, {"id": 2, "title": "The Wall Of Rain"}]
        results = [_decided(1, "The Wall Of Rain", partial), {**_decided(2, "The Wall Of Rain", other)}]
        if other != full:
            results[1] = {**results[1], "release_mbid": "rel-other"}
        _earlier_partial_copies(albums, [{"group": {"id": "grp-wall"}, "remote": {"first_release_date": "1994"}}] * 2, results)
        assert results[0]["release_mbid"] == "rel-wall-1994"


def test_a_partial_copy_decided_in_another_group_than_its_evidence_dates_keeps_its_release():
    from music_app.services.musicbrainz_release_identity import _earlier_partial_copies
    albums = [{"id": 1, "title": "The Wall Of Rain", "year": "1991"}, {"id": 2, "title": "The Wall Of Rain", "year": "1994"}]
    evidences = [{"group": {"id": "grp-other"}, "remote": {"first_release_date": "1994"}},
                 {"group": {"id": "grp-wall"}, "remote": {"first_release_date": "1994"}}]
    results = [_decided(1, "The Wall Of Rain", ["durations", "incomplete", "partial_copy", "track_list"]),
               _decided(2, "The Wall Of Rain", ["durations", "track_count", "track_list", "year"])]
    _earlier_partial_copies(albums, evidences, results)
    assert results[0]["release_mbid"] == "rel-wall-1994"


def test_a_disc_whose_release_other_local_albums_hold_too_keeps_the_release_title():
    # A double album split into a CD1 and a CD2 album is one album split in two: they are proposed to be combined,
    # not renamed after their discs.
    media = _box_media("Harbour Tales: Remixed & Unreleased")
    assert _album_title_row(4, media, other_discs_local=True) == "Harbour Tales: Treasures Collection"
