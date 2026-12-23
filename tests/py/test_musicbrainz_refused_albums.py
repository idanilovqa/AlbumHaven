"""Albums whose release fits are not refused for the way they are compared: two long songs of one length, an
edition whose lengths fit beside one read alike, works at other places, an album artist of several names."""
from __future__ import annotations

from music_app.services.musicbrainz_enrichment import _fetch_tracks
from music_app.services.musicbrainz_evidence import _another_work_in_place, album_signals
from music_app.services.musicbrainz_release_identity import artistless_decisions, fold_copies

GROUP = "5d0f3f0a-7a51-4c7e-8f7c-000000900400"
NEAR, FITTING = (f"5d0f3f0a-7a51-4c7e-8f7c-00000090041{n}" for n in (1, 2))


def _files(songs, disc=None):
    return [{"id": 900100 + number, "title": title, "duration_seconds": float(seconds), "disc_number": disc,
             "track_number": number} for number, (title, seconds) in enumerate(songs, 1)]


def _listed(songs):
    return [{"title": title, "length": int(seconds * 1000), "position": number}
            for number, (title, seconds) in enumerate(songs, 1)]


# A whole-album file ------------------------------------------------------------------------------

def test_two_long_songs_of_one_length_are_both_songs():
    album = {"title": "Tidewheel", "tracks": _files([("Tidewheel", 1560), ("Tidewheel (Instrumental)", 1561)])}
    assert fold_copies(album)["tracks"] == album["tracks"]


def test_a_whole_album_file_beside_the_albums_songs_is_still_set_aside():
    songs = _files([("Copper Tide", 700), ("Willow Stair", 650)])
    whole = {"id": 900199, "title": "Tidewheel", "duration_seconds": 1352.0, "disc_number": None, "track_number": 9}
    assert [track["title"] for track in fold_copies({"title": "Tidewheel", "tracks": [*songs, whole]})["tracks"]] \
        == ["Copper Tide", "Willow Stair"]


# The edition whose lengths fit --------------------------------------------------------------------

class _Mirror:
    remaining = 40

    def __init__(self, near, fitting):
        self.near, self.fitting, self.calls = near, fitting, []

    def call(self, method, *_args, **_kwargs):
        self.calls.append(method)
        if method == "release_group_tracks":
            return {"classification": "complete", "tracks": self.near, "release_id": NEAR, "other_releases": True}
        assert method == "release_group_editions", method
        return {"classification": "complete", "releases": [
            {"id": release_id, "title": "Lantern Tide", "date": "2016-08-24",
             "media": [{"position": 1, "tracks": tracks}]}
            for release_id, tracks in ((NEAR, self.near), (FITTING, self.fitting))]}


def test_an_album_found_by_its_tracks_takes_the_edition_whose_lengths_fit():
    names = ["Copper Tide", "Willow Stair", "North Lantern Road", "Salt Meadow", "Quiet Harbour"]
    songs = [(name, 180 + 20 * number) for number, name in enumerate(names)]
    # The closest release has the same titles, each length several seconds off, not all one way.
    near = _listed([(name, seconds + (5 if number % 2 else -5)) for number, (name, seconds) in enumerate(songs)])
    mirror = _Mirror(near, _listed(songs))
    evidence = {"title": "tracks", "group": {"id": GROUP, "title": "Lantern Tide"}, "signals": set(), "level": None,
                "remote": {"first_release_date": "2016-08-24"}, "release_id": None}
    _fetch_tracks(evidence, {"title": "Other Name", "year": 2016, "tracks": _files(songs)}, mirror)
    assert (evidence["release_id"], evidence["level"]) == (FITTING, "strong")
    # One listing of the group's editions, never one request an edition.
    assert mirror.calls.count("release_group_editions") == 1


class _OrderedMirror(_Mirror):
    """The group's closest release first, then the other one, as ``release_group_tracks`` gives them."""

    def call(self, method, *args, **kwargs):
        if method != "release_group_tracks" or NEAR not in kwargs["exclude"]:
            return super().call(method, *args, **kwargs)
        self.calls.append(method)
        return {"classification": "complete", "tracks": self.fitting, "release_id": FITTING, "other_releases": False}


def test_an_edition_with_every_length_in_place_leads_one_that_only_shares_the_titles():
    names = ["Copper Tide", "Willow Stair", "North Lantern Road", "Salt Meadow", "Quiet Harbour", "Fen Arbour"]
    songs = [(name, 150 + 23 * number) for number, name in enumerate(names)]
    # The same music under working titles, and an edition of longer versions, in another order,
    # under the album's own.
    working = _listed([(f"{word} Sketch", seconds) for word, (_, seconds) in
                       zip(("Dawn", "Gallop", "Rain", "Chorale", "Counterpoint", "Dusk"), songs)])
    longer = _listed([(f"{name} (extended)", seconds + (60 if number % 2 else 1))
                      for number, (name, seconds) in reversed(list(enumerate(songs[:4])))])
    evidence = {"title": "exact", "group": {"id": GROUP, "title": "Lantern Tide"}, "signals": set(), "level": None,
                "remote": {"first_release_date": "2016-08-24"}, "release_id": None}
    _fetch_tracks(evidence, {"title": "Lantern Tide", "year": 2016, "tracks": _files(songs)},
                  _OrderedMirror(working, longer))
    assert evidence["release_id"] == NEAR and {"lengths_proven", "track_count"} <= evidence["signals"]


# Classical works at other places --------------------------------------------------------------------

def _works(numbers):
    return [(f"Symphony No. {number} in D major: {movement}", 300 + 37 * number + 11 * place)
            for number in numbers for place, movement in enumerate(("I. Allegro", "II. Andante", "III. Presto"))]


def test_works_the_release_holds_at_other_places_are_not_other_works():
    # Discs 2 and 4 of a box: compared from the box's first track, every place holds another work.
    signals = album_signals({"title": "Symphonies Nos. 2 & 4", "tracks": _files(_works((2, 4)))},
                            {"tracks": _listed(_works((1, 2, 3, 4)))})
    assert "tracks_differ" not in signals and "track_list" in signals


def test_works_the_release_does_not_hold_are_other_works():
    signals = album_signals({"title": "Symphonies", "tracks": _files(_works((7, 8)))},
                            {"tracks": _listed(_works((1, 2)))})
    assert "tracks_differ" in signals and "track_list" not in signals


def test_a_work_the_release_holds_only_at_another_length_is_another_recording():
    slower = [(title, seconds + 60) for title, seconds in _works((2, 4))]
    signals = album_signals({"title": "Symphonies Nos. 2 & 4", "tracks": _files(slower)},
                            {"tracks": _listed(_works((1, 2, 3, 4)))})
    assert "tracks_differ" in signals and "track_list" not in signals


def test_files_sharing_a_place_without_a_disc_number_are_not_compared_by_place():
    # The first and last disc of a box carry no disc number: their songs share places, so no place is known.
    # Their lengths are of another mastering, seconds off.
    listed = _works((1, 2, 3, 4))
    local = [{**track, "disc_number": disc, "track_number": place, "duration_seconds": track["duration_seconds"] + 5}
             for number, track in enumerate(_files(listed))
             for disc, place in [((None, 2, 3, None)[number // 3], number % 3 + 1)]]
    signals = album_signals({"title": "Symphonies", "tracks": local}, {"tracks": _listed(listed)})
    assert "tracks_differ" not in signals and "track_list" in signals
    other = album_signals({"title": "Symphonies", "tracks": local}, {"tracks": _listed(_works((5, 6, 7, 8)))})
    assert "tracks_differ" in other and "track_list" not in other


def test_files_without_any_track_number_do_not_share_a_place():
    # A song only named like a work ("One Note Symphony") refuses nothing by itself.
    songs = [("Copper Tide", 200), ("One Note Symphony", 283), ("Willow Stair", 240)]
    local = [{**track, "track_number": None} for track in _files(songs)]
    for listed in ([], [("Salt Meadow", 100), ("Quiet Harbour", 150)], songs):
        assert not _another_work_in_place(local, _listed(listed))


def test_a_release_naming_no_works_holds_no_other_works():
    local = [{**track, "track_number": number % 3 + 1} for number, track in enumerate(_files(_works((1, 2))))]
    assert not _another_work_in_place(local, [])
    assert not _another_work_in_place(local, _listed([("Copper Tide", 200), ("Willow Stair", 240)]))


# Albums with no local artist ------------------------------------------------------------------------

def _decided(album_artist, credit, signals, *, tracks=3):
    album = {"id": 900001, "title": "Winter Lights", "tracks": _files([("Song", 200)] * tracks)}
    result = {"local_album_id": 900001, "state": "release", "release_mbid": NEAR, "release_group_mbid": GROUP,
              "signals": sorted(signals), "diagnostic": None}
    release = {"id": NEAR, "artist_credit": [{"name": name, "artist_name": name, "artist_mbid": None} for name in credit]}
    decided = artistless_decisions({"local_name": album_artist, "albums": [album]},
                                   {"albums": [result], "releases": {NEAR: release}})["albums"][0]
    return decided["state"], decided["diagnostic"]


TRACKS = {"track_list", "track_count", "durations"}


def test_an_album_artist_of_several_names_takes_a_release_crediting_one_when_titles_and_lengths_agree():
    assert _decided("Ada North / Ben South", ("Ada North",), TRACKS) == ("release", None)
    # A duo's own "y" or "&" is no further name to credit.
    assert _decided("Ada North / Mira y Tomas", ("Ada North", "Mira y Tomas"), TRACKS) == ("release", None)


def test_a_release_crediting_none_of_the_names_or_without_agreeing_lengths_stays_refused():
    assert _decided("Ada North / Ben South", ("Cy West",), TRACKS) == ("unresolved", "artist_differs")
    assert _decided("Ada North / Ben South", ("Ada North",), TRACKS - {"durations"}) == ("unresolved", "artist_differs")


def test_a_compilation_whose_every_length_is_in_place_needs_no_title_list():
    proven = {"lengths_proven", "track_count", "durations"}
    assert _decided("Various Artists", ("Ada North",), proven) == ("release", None)
    assert _decided("Various Artists", ("Ada North",), proven, tracks=1) == ("unresolved", "title_only")
