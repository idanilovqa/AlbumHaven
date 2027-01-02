"""Albums of an artist without a MusicBrainz identity, found by title and credit: what never decides.

A release found by its title is such an album's own only when its credit names the local artist (by
name, alias, family name or as one participant of a local collaboration), and only for the version
the local title names; another artist's release needs every song and length, on more than one song.
Copies of a song and a whole-album file never make an album's songs differ.
"""
from __future__ import annotations

from music_app.services.musicbrainz_release_identity import _credited_release

GROUP = "00000000-0000-4000-8000-0000000000a1"
RELEASE = "00000000-0000-4000-8000-0000000000b1"
CREDITED = "00000000-0000-4000-8000-0000000000c1"
TRACKS = ["Lantern Gate", "Copper Tide", "Northbound"]


def _album(title="Lantern Gate", tracks=TRACKS, year=2016):
    return {"id": 1, "title": title, "year": year,
            "tracks": [{"title": name, "duration_seconds": 200 + index, "disc_number": 1, "track_number": index + 1}
                       for index, name in enumerate(tracks)]}


class _Mirror:
    """Every release search finds the one release; its tracks are the album's own."""

    def __init__(self, *, credit="Lantern Collective", aliases=(), tracks=TRACKS, primary_type="Album",
                 title="Lantern Gate", date="2016-03-01"):
        self.credit, self.aliases, self.tracks = credit, list(aliases), list(tracks)
        self.primary_type, self.title, self.date = primary_type, title, date
        self.calls, self.refused = [], set()

    def call(self, method, *args, **kwargs):
        self.calls.append(method)
        if method == "search_releases":
            return {"classification": "complete", "releases": [{
                "id": RELEASE, "title": self.title, "date": self.date, "track_count": len(self.tracks),
                "release_group_id": GROUP, "release_group_title": self.title,
                "credits": [{"name": self.credit, "artist_mbid": CREDITED, "artist_name": self.credit}]}]}
        if method == "search_release_groups":
            return {"classification": "not_found", "release_groups": []}
        if method == "search_recording_releases":
            # The songs are on the one release too.
            return self.call("search_releases")
        if method == "lookup_release_tracklist":
            return {"classification": "complete", "release": {
                "id": RELEASE, "title": self.title, "date": self.date, "release_group_id": GROUP,
                "artist_credit": [{"name": self.credit, "artist_mbid": CREDITED, "join_phrase": ""}],
                "media": [{"position": 1, "tracks": [{"position": index + 1, "title": name, "length": (200 + index) * 1000}
                                                      for index, name in enumerate(self.tracks)]}]}}
        if method == "lookup_release_group":
            return {"classification": "complete", "release_group": {
                "id": GROUP, "title": self.title, "primary_type": self.primary_type, "secondary_types": [],
                "first_release_date": self.date}}
        if method == "release_group_editions":
            return {"classification": "complete", "releases": []}
        if method == "lookup_artist":
            return {"classification": "matched", "artist": {
                "mbid": CREDITED, "canonical_name": self.credit,
                "aliases": [{"name": name, "primary": False} for name in self.aliases]}}
        raise AssertionError(method)


def _state(album, local_name, mirror):
    result, _release = _credited_release(album, local_name, mirror)
    return result["state"], result["diagnostic"]


# A. A release credited to an unrelated artist name never decides.

def test_a_release_credited_to_an_unrelated_name_never_decides_even_when_the_credit_search_found_it():
    # Two of three songs in common is enough for the artist's own release, never for another's.
    partly = _Mirror(credit="Lantern Collective", tracks=[*TRACKS[:2], "Ember Road"])
    assert _state(_album(), "Orin Vale & The Glass Assembly", partly) == ("unresolved", "artist_differs")
    assert _state(_album(), "Lantern Collective", _Mirror(tracks=[*TRACKS[:2], "Ember Road"]))[0] != "unresolved"


def test_another_artists_release_with_every_song_and_length_is_still_flagged_not_trusted_as_the_artists():
    result, _release = _credited_release(_album(), "Soundtrack", _Mirror(credit="Lantern Collective"))
    assert result["state"] == "release" and "artist_differs" in result["signals"]


def test_a_credit_naming_the_artist_by_name_alias_or_as_a_participant_decides():
    assert _state(_album(), "Lantern Collective", _Mirror())[0] == "release"
    assert _state(_album(), "The Lantern Collective", _Mirror())[0] == "release", "equal under name keys"
    assert _state(_album(), "Laterna Kollektiv", _Mirror(aliases=["Laterna Kollektiv"]))[0] == "release", "an alias"
    assert _state(_album(), "Lantern Collective & Orin Vale", _Mirror())[0] == "release", "one participant"


def test_a_one_word_participant_names_the_credited_artist_by_family_name():
    # "Orinov feat. Vale" credited to "Ilya Orinov": the participant is the credited artist.
    partly = [*TRACKS[:2], "Ember Road"]
    assert _state(_album(), "Orinov feat. Vale", _Mirror(credit="Ilya Orinov", tracks=partly))[0] == "release"
    # A first name, or a word inside the name, is no family name.
    assert _state(_album(), "Ilya feat. Vale", _Mirror(credit="Ilya Orinov", tracks=partly))[0] == "unresolved"
    assert _state(_album(), "Orinov", _Mirror(credit="Ilya Orinov", tracks=partly))[0] == "unresolved", \
        "a solo name is compared whole"

def test_an_unrelated_credit_is_never_looked_up_twice_for_its_aliases():
    mirror = _Mirror(credit="Lantern Collective")
    _state(_album(), "Orin Vale", mirror)
    assert mirror.calls.count("lookup_artist") == 1


# B. One song never proves another artist's release.

def test_one_song_credited_to_an_unrelated_artist_never_decides():
    one = _album(tracks=["Lantern Gate"])
    unrelated = _Mirror(credit="Lantern Collective", tracks=["Lantern Gate"], primary_type="Single")
    assert _state(one, "Orin Vale", unrelated) == ("unresolved", "artist_differs")


def test_the_artists_own_one_song_album_or_single_still_decides():
    one = _album(tracks=["Lantern Gate"])
    assert _state(one, "Lantern Collective", _Mirror(tracks=["Lantern Gate"], primary_type="Single"))[0] == "release"
    assert _state(_album(), "Lantern Collective", _Mirror(primary_type="Single"))[0] == "release"
    # Another artist's Single with every song and length still counts, flagged.
    result, _release = _credited_release(_album(), "Orin Vale", _Mirror(primary_type="Single"))
    assert result["state"] == "release" and "artist_differs" in result["signals"]


# C. A year in the local title names its version; a tag year chooses no edition.

def test_a_year_in_the_local_title_that_the_release_lacks_names_another_version():
    from music_app.services.musicbrainz_release_identity import _resolve

    album = _album(title="Lantern Gate 2021", year=2021)
    # Only another version exists: MusicBrainz lacks this one, so it is missing (flagged), never
    # its release group.
    [result] = _resolve({"local_name": "Lantern Collective"}, [album], _Mirror(date="2015-12-28"))["albums"]
    assert (result["state"], result["diagnostic"]) == ("unresolved", "no_title_match")
    assert result["release_group_mbid"] is None and result["release_mbid"] is None
    assert _state(album, "Lantern Collective", _Mirror(title="Lantern Gate 2021", date="2021-04-01"))[0] == "release"


def test_a_tag_year_alone_never_refuses_an_edition():
    # Tags often carry the recording year (1985 for an album first released in 1997), or a
    # year the release's undated group does not show: the title names a version, the tag does not.
    assert _state(_album(year=1985), "Lantern Collective", _Mirror(date="1997"))[0] == "release"
    assert _state(_album(year=1994), "Lantern Collective", _Mirror(date=None))[0] == "release"


def test_among_certain_editions_the_earliest_is_chosen_whatever_the_tags_year():
    later = "00000000-0000-4000-8000-0000000000b2"

    class Editions(_Mirror):
        def call(self, method, *args, **kwargs):
            found = super().call(method, *args, **kwargs)
            if method == "search_releases":
                # The later edition first, as a search may list it.
                [first] = found["releases"]
                found["releases"] = [{**first, "id": later, "date": "2008"}, first]
            if method == "lookup_release_tracklist":
                found["release"] = {**found["release"], "id": args[0]}
            return found

    for year, expected in ((2005, RELEASE), (2008, RELEASE), (None, RELEASE)):
        result, _release = _credited_release(_album(year=year), "Lantern Collective", Editions(date="2005-03-07"))
        assert (result["state"], result["release_mbid"]) == ("release", expected), year


def test_among_editions_holding_the_album_and_more_the_closest_lengths_win_then_the_earliest():
    # Five tracks for three files: a partial copy, never certain. The later edition is listed second.
    later = "00000000-0000-4000-8000-0000000000b3"

    class Editions(_Mirror):
        gaps = {}

        def call(self, method, *args, **kwargs):
            found = super().call(method, *args, **kwargs)
            if method == "search_releases":
                [first] = found["releases"]
                found["releases"] = [first, {**first, "id": later, "date": "2016-05-20"}]
            if method == "lookup_release_tracklist":
                [medium] = found["release"]["media"]
                tracks = [{**track, "length": track["length"] + self.gaps[args[0]] * 1000} for track in medium["tracks"]]
                found["release"] = {**found["release"], "id": args[0], "media": [{**medium, "tracks": tracks}]}
            return found

    for earliest_gap, later_gap, expected in ((2, 0, later), (1, 0, RELEASE), (0, 2, RELEASE)):
        mirror = Editions(date="2016-03-01", tracks=[*TRACKS, "Ember Road", "Quiet Field"])
        mirror.gaps = {RELEASE: earliest_gap, later: later_gap}
        for year in (2016, None):
            result, _release = _credited_release(_album(year=year), "Lantern Collective", mirror)
            assert (result["state"], result["release_mbid"]) == ("release", expected), (earliest_gap, later_gap, year)


# N. Albums are matched by their songs, not their folders: copies of a song count once.

SEVEN = ["Lantern Gate", "Copper Tide", "Northbound", "Ember Road", "Glass Harbor", "Quiet Field", "Last Light"]


def _copies(*, title="Lantern Gate", whole=True, second_titles=SEVEN):
    tracks = [{"title": name, "duration_seconds": 300 + index, "disc_number": 1, "track_number": index + 1}
              for index, name in enumerate(SEVEN)]
    tracks += [{"title": name, "duration_seconds": 301 + index, "disc_number": 1, "track_number": index + 1}
               for index, name in enumerate(second_titles)]
    if whole:
        tracks.append({"title": f"{title} [EP]", "duration_seconds": 2130, "disc_number": 1, "track_number": 1})
    return {"id": 1, "title": title, "year": 2008, "tracks": tracks}


def test_copies_of_each_song_and_a_whole_album_file_count_as_the_album_once():
    from music_app.services.musicbrainz_track_order import track_order_proposals

    from music_app.services.musicbrainz_release_identity import _resolve

    reordered = [SEVEN[1], SEVEN[0], *SEVEN[2:]]
    mirror = _Mirror(credit="Lantern Collective", tracks=reordered, title="Lantern Gate EP", date="2008")
    [result] = _resolve({"local_name": "Lantern Collective"}, [_copies()], mirror)["albums"]
    assert result["state"] == "release"
    assert {"track_count", "track_list"} <= set(result["signals"])
    # Every copy keeps its place in the pairing; the whole-album file is on no release track. The
    # places repeat, so no track-order move is proposed: one move per place, or none.
    pairing = result["edition"]["track_pairing"]
    assert len(pairing) == 14 and result["edition"]["match_quality"] == "reordered"
    assert track_order_proposals(pairing, one_disc=False) == []


def test_copies_that_disagree_at_a_place_are_compared_as_they_are():
    from music_app.services.musicbrainz_release_identity import fold_copies

    other = [*SEVEN[:6], "Another Song"]
    album = _copies(second_titles=other)
    assert fold_copies(album)["tracks"] == album["tracks"]


def test_a_long_track_named_like_the_album_is_set_aside_only_when_it_is_most_of_the_album():
    from music_app.services.musicbrainz_release_identity import fold_copies

    assert len(fold_copies(_copies())["tracks"]) == 7
    short = _copies()
    short["tracks"][-1]["duration_seconds"] = 1100
    assert len(fold_copies(short)["tracks"]) == 15, "under 20 minutes it is a song"
    alone = {"id": 1, "title": "Lantern Gate", "tracks": [
        {"title": "Lantern Gate", "duration_seconds": 1400, "disc_number": 1, "track_number": 1}]}
    assert fold_copies(alone) == alone, "a one-song album's song is never set aside"
    named_otherwise = _copies()
    named_otherwise["tracks"][-1]["title"] = "Northbound Suite"
    assert len(fold_copies(named_otherwise)["tracks"]) == 15
