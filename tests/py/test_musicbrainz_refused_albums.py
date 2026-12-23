"""Albums whose release fits are not refused for the way they are compared: two long songs of one length, an
edition whose lengths fit beside one read alike, works at other places, an album artist of several names."""
from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from music_app.services.musicbrainz_enrichment import _fetch_tracks
from music_app.services.musicbrainz_evidence import _another_work_in_place, album_level, album_signals
from music_app.services.musicbrainz_client import MusicBrainzClient
from music_app.services.musicbrainz_correction_kinds import compare_album
from music_app.services.musicbrainz_corrections_write import album_updates
from music_app.services.musicbrainz_enrichment import _provider_outcome
from music_app.services.musicbrainz_release_identity import (
    _decision,
    _choose_edition,
    _pair_second_copy,
    artistless_decisions,
    certainty_marker,
    fold_copies,
)
from music_app.services.musicbrainz_track_order import pair_copies, pair_tracks, release_signals, track_order_proposals
from music_app.services.tracklist_sections import matchable_tracks, tag_places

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


def test_a_song_named_symphony_without_a_number_or_key_is_no_other_work():
    songs = [("Symphony of Lanterns (Live)", 259), ("Copper Tide", 180), ("Willow Stair", 201), ("Salt Meadow", 222)]
    files = [{**file, "track_number": number} for file, number in zip(_files(songs), (1, 1, 2, 2))]
    assert not _another_work_in_place(files, _listed(songs))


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

def _decided(album_artist, credit, signals, *, tracks=3, songs=()):
    album = {"id": 900001, "title": "Winter Lights", "tracks": _files([("Song", 200)] * tracks)}
    result = {"local_album_id": 900001, "state": "release", "release_mbid": NEAR, "release_group_mbid": GROUP,
              "signals": sorted(signals), "diagnostic": None}

    def credited(names):
        return [{"name": name, "artist_name": name, "artist_mbid": None} for name in names]

    release = {"id": NEAR, "artist_credit": credited(credit),
               "media": [{"position": 1, "tracks": [{"title": "Song", "artist_credit": credited(names)} for names in songs]}]}
    decided = artistless_decisions({"local_name": album_artist, "albums": [album]},
                                   {"albums": [result], "releases": {NEAR: release}})["albums"][0]
    return decided["state"], decided["diagnostic"]


TRACKS = frozenset({"track_list", "track_count"})
EVERYTHING = TRACKS | {"durations", "year"}
MATCHED, REFUSED = ("release", None), ("unresolved", "artist_differs")


def test_each_name_of_the_album_artist_is_credited_on_the_album_or_on_its_songs():
    assert _decided("Ada North / Ben South", ("Ada North",), TRACKS, songs=[("Ada North",), ("Ben South",)]) == MATCHED
    assert _decided("Ada North / Ben South", ("Ada North",), TRACKS, songs=[("Ada North",)]) == REFUSED


def test_a_credited_name_is_compared_whole_before_it_is_split():
    # The duo's "y" and the band's comma are part of one credited artist's name.
    assert _decided("Ada North / Mira y Tomas", ("Ada North", "Mira y Tomas"), TRACKS) == MATCHED
    assert _decided("Fern, Lantern / Ada North", ("Fern, Lantern", "Ada North"), TRACKS) == MATCHED
    # Half of that name is another artist, unless the whole name is the album's.
    assert _decided("Ada North / Tomas", ("Ada North", "Mira y Tomas"), TRACKS) == REFUSED


def test_one_name_credited_nowhere_needs_everything_else_to_agree():
    assert _decided("Ada North / Ben South", ("Ada North",), EVERYTHING) == MATCHED
    for missing in ("year", "durations", "track_count"):
        assert _decided("Ada North / Ben South", ("Ada North",), EVERYTHING - {missing}) == REFUSED, missing
    assert _decided("Ada North / Ben South", ("Cy West",), EVERYTHING) == REFUSED


def test_a_compilation_whose_every_length_is_in_place_needs_no_title_list():
    proven = {"lengths_proven", "track_count", "durations"}
    assert _decided("Various Artists", ("Ada North",), proven) == MATCHED
    assert _decided("Various Artists", ("Ada North",), proven, tracks=1) == ("unresolved", "title_only")


def test_a_placeholder_name_names_no_side():
    assert _decided("V/A", ("Ada North",), TRACKS) == _decided("[unknown]", ("Ada North",), TRACKS) == MATCHED


# One song ---------------------------------------------------------------------------------------------

def _one_song(signals, *, title="exact", seconds=2490.0, listed=2490.6):
    album = {"id": 900001, "title": "Copper Tide", "year": 1986, "tracks": _files([("Copper Tide", seconds)])}
    decided = _decision(album, {"title": title, "group": {"id": GROUP}, "signals": set(signals), "level": "strong",
                                "release_id": NEAR, "disc": None,
                                "remote": {"tracks": _listed([("Copper Tide", listed or 0)])}})
    return decided["state"], decided["signals"]


def test_a_song_whose_length_musicbrainz_lacks_is_matched_as_uncertain():
    signals = {"track_list", "track_count", "year", "lengths_unknown"}
    state, stored = _one_song(signals, listed=None)
    assert state == "release" and "lengths_unknown" in stored and not {"durations", "lengths_proven"} & set(stored)
    assert certainty_marker(state, stored) == ("cautious", ["one_song_length_unknown"])
    assert _one_song(signals, title="tracks", listed=None)[0] == "release"
    for missing in ("track_list", "track_count", "year"):
        assert _one_song(signals - {missing}, listed=None)[0] == "unresolved", missing


def test_a_release_of_one_song_matches_when_its_length_is_within_fifteen_seconds():
    signals = {"track_list", "track_count", "year"}
    for apart in (5, 7, 10, 15):
        assert _one_song(signals, seconds=150.0, listed=150.0 + apart)[0] == "release", apart
        assert _one_song(signals - {"year"}, seconds=150.0 + apart, listed=150.0)[0] == "release", apart
    for apart in (16, 29, 30, 41):
        assert _one_song(signals, seconds=2490.0, listed=2490.0 + apart)[0] == "unresolved", apart
        assert _one_song(signals | {"durations"}, seconds=2490.0, listed=2490.0 + apart)[0] == "unresolved", apart
    assert _one_song(signals, title="tracks", seconds=150.0, listed=157.0)[0] == "unresolved"
    assert _one_song(signals - {"track_list"}, seconds=150.0, listed=157.0)[0] == "unresolved"


def test_another_year_never_refuses_a_song_of_the_same_title_and_length():
    signals = {"track_list", "track_count", "durations"}
    assert _one_song(signals)[0] == "release"
    # A long song's own 1 % is no exact length; nor is a title only near the album's.
    assert _one_song(signals, listed=2470)[0] == "unresolved"
    assert _one_song(signals, title="tracks")[0] == "unresolved"


# Songs of several disc images --------------------------------------------------------------------------

def test_the_songs_of_three_images_take_each_images_disc():
    played = [{**track, "id": 900100 + 10 * disc + track["track_number"], "cue_disc": disc}
              for disc in (1, 2, 3) for track in _files([("Copper Tide", 200), ("Willow Stair", 240)])]
    songs = matchable_tracks(sorted(played, key=lambda track: track["track_number"]))
    assert [(track["disc_number"], track["track_number"]) for track in songs] == [
        (1, 1), (1, 2), (2, 1), (2, 2), (3, 1), (3, 2)]
    # The decision names each file by its own tags again.
    decision = {"edition": {"track_pairing": [{"disc_number": 2, "track_number": 1}]}}
    tag_places(songs, decision)
    assert decision["edition"]["track_pairing"] == [{"disc_number": 1, "track_number": 1}]
    tagged = matchable_tracks([{**track, "disc_number": 7} for track in played])
    assert {track["disc_number"] for track in tagged} == {7}, "a song's own disc number stays"


# Copies ----------------------------------------------------------------------------------------------

def test_every_copys_file_takes_its_songs_release_track_and_its_own_length():
    songs = [("Copper Tide", 200), ("Willow Stair", 240)]
    first, second = _files(songs), [{**track, "id": track["id"] + 50, "duration_seconds": track["duration_seconds"] + 2}
                                    for track in _files(songs)]
    folded = fold_copies({"title": "Tide", "tracks": [*first, *second]})
    result = {"edition": {"track_pairing": pair_tracks(folded["tracks"], {"media": [
        {"position": 1, "tracks": _listed(songs)}]})["pairing"]}}
    pair_copies(folded, result["edition"]["track_pairing"])
    assert [(entry["local_track_id"], entry["release_position"], entry["length_delta_s"])
            for entry in result["edition"]["track_pairing"]] == [
        (900101, 1, 0.0), (900102, 2, 0.0), (900151, 1, 2.0), (900152, 2, 2.0)]


# A large artist's pages -------------------------------------------------------------------------------

def _paged_client(total, slow_from=1000):
    asked = []

    def get_json(url, _agent, **_options):
        query = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
        limit, offset = int(query["limit"]), int(query["offset"])
        asked.append((limit, offset))
        if limit >= slow_from:
            return None, {"status": "timeout"}
        return {"release-count": total, "releases": [
            {"id": f"00000000-0000-4000-8000-{number:012d}", "title": f"Release {number}"}
            for number in range(offset, min(total, offset + limit))]}, {}

    return MusicBrainzClient(base_url="http://127.0.0.1:1/ws/2", user_agent="Test/1.0", get_json=get_json), asked


def test_a_page_that_runs_out_of_time_is_asked_again_as_half_a_page():
    client, asked = _paged_client(260, slow_from=100)
    found = client.browse_release_discs(NEAR)
    assert found["classification"] == "complete" and len({release["id"] for release in found["releases"]}) == 260
    assert asked == [(100, 0), (50, 0), (50, 50), (50, 100), (50, 150), (50, 200), (50, 250)]
    client, asked = _paged_client(260)
    assert len(client.browse_release_discs(NEAR)["releases"]) == 260 and asked == [(100, 0), (100, 100), (100, 200)]
    client, asked = _paged_client(900)
    assert len(client.browse_release_discs(NEAR)["releases"]) == 300, "no more releases than before"


def test_half_a_page_out_of_time_too_is_an_outage_whose_reason_is_kept():
    client, asked = _paged_client(260, slow_from=50)
    failed = client.browse_release_discs(NEAR)
    assert failed["classification"] == "provider_unavailable" and asked == [(100, 0), (50, 0)]
    assert _provider_outcome(failed)["safe_error"] == "MusicBrainz provider is temporarily unavailable (timeout)."


def _tagged_and_untagged_copy():
    """An album tagged disc 1, and its copy in another folder whose files carry no disc tag and one lower-case title."""
    songs = [("Copper Tide", 200), ("Willow Stair", 240)]
    tagged = _files(songs, disc=1)
    bare = [{**track, "id": track["id"] + 50, "disc_number": None, "folder": "Other"} for track in _files(songs)]
    bare[1]["title"] = "willow stair"
    media = [{"position": 1, "tracks": _listed(songs)}]
    folded = fold_copies({"title": "Tide", "tracks": [*tagged, *bare]})
    result = {"edition": {"track_pairing": pair_tracks(folded["tracks"], {"media": media})["pairing"]}}
    pair_copies(folded, result["edition"]["track_pairing"])
    return [*tagged, *bare], media, result["edition"]["track_pairing"]


def test_a_correction_of_an_untagged_copy_is_written_to_that_copys_file_alone():
    files, media, pairing = _tagged_and_untagged_copy()
    assert [(entry["disc_number"], entry["track_number"], entry["local_track_id"]) for entry in pairing] == [
        (1, 1, 900101), (1, 2, 900102), (0, 1, 900151), (0, 2, 900152)]
    tracks = [{**track, "track_id": track["id"], "artist": "Fen Arbour", "path": f"/music/{track['id']}.flac"} for track in files]
    credit = [{"name": "Fen Arbour"}]
    rows = compare_album({
        "title": "Tide", "artist_name": "Fen Arbour", "release_title": "Tide", "release_credit": "Fen Arbour",
        "media": [{**medium, "tracks": [{**track, "artist_credit": credit} for track in medium["tracks"]]} for medium in media],
        "tracks": tracks, "pairing_entries": pairing, "pairing": {"match_quality": "order_exact", "pairing": {
            (entry["disc_number"], entry["track_number"]): (entry["release_disc"], entry["release_position"])
            for entry in pairing}}})["rows"]
    titles = [row for row in rows if row["field"] == "title"]
    assert [(row["disc_number"], row["track_number"], row["proposed_value"]) for row in titles] == [(0, 2, "Willow Stair")]
    assert album_updates({"rows": titles, "tracks": tracks})[0] == {"/music/900152.flac": {"title": "Willow Stair"}}


def test_the_missing_disc_tag_of_an_untagged_copy_is_proposed_for_that_copy():
    _files_held, _media, pairing = _tagged_and_untagged_copy()
    assert [(row["field"], row["disc_number"], row["track_number"], row["proposed_value"])
            for row in track_order_proposals(pairing, one_disc=False, in_order=True)] == [
        ("disc_number", 0, 1, "1"), ("disc_number", 0, 2, "1")]


def test_a_second_copy_with_a_song_ripped_or_spelled_differently_is_paired_once_the_release_is_decided():
    songs = [("Copper Tide", 200), ("Willow Stair", 240), ("North Lantern Road", 254), ("Slow Ember", 305),
             ("Paper Harbour", 180), ("Glass Field", 210)]

    def paired(*changed):
        second = [{**track, "id": track["id"] + 50} for track in _files(songs)]
        for number, change in changed:
            second[number - 1].update(change)
        album = {"title": "Tide", "tracks": [*_files(songs), *second]}
        assert fold_copies(album) is album or not changed, "compared as it is"
        result = {"editions_aside": [second], "edition": {"track_pairing": pair_tracks(_files(songs), {"media": [
            {"position": 1, "tracks": _listed(songs)}]})["pairing"]}}
        _pair_second_copy(album, result)
        return ([(entry["local_track_id"], entry["release_position"]) for entry in result["edition"]["track_pairing"][6:]],
                [[track["id"] for track in files] for files in result["editions_aside"]])

    every = [(900150 + number, number) for number in range(1, 7)]
    assert paired((2, {"duration_seconds": 258.0}), (5, {"title": "05xPaper Harbour"})) == (every, [])
    # Neither its title nor its length: a song of its own.
    assert paired((2, {"title": "Night One", "duration_seconds": 99.0})) == (
        [entry for entry in every if entry[1] != 2], [[900152]])
    # Half of the lengths differ: another edition, not a copy.
    longer = [(number, {"duration_seconds": 400.0}) for number in (1, 2, 3)]
    assert paired(*longer) == ([], [[900150 + number for number in range(1, 7)]])
    # Every length the same: a copy, however its titles are written.
    written = [(number, {"title": f"Mira Solane, song {number}"}) for number in range(1, 7)]
    assert paired(*written) == (every, [])


def test_a_side_credited_nowhere_needs_every_song_in_title_and_length_where_the_year_differs():
    songs = [("Copper Tide", 200), ("Willow Stair", 240), ("Slow Ember", 305)]

    def state(delta=0.0, signals=("durations", "track_count", "track_list"), name="Mira Solane / Tomas Verrin"):
        pairing = [{"local_track_id": 900101 + number, "release_disc": 1, "release_position": number + 1,
                    "length_delta_s": delta, "joined": False} for number in range(3)]
        outcome = {"releases": {"r": {"artist_credit": [{"name": "Mira Solane", "artist_name": "Mira Solane"}], "media": []}},
                   "albums": [{"local_album_id": 900001, "state": "release", "release_mbid": "r", "signals": list(signals),
                               "edition": {"match_quality": "order_exact", "track_pairing": pairing,
                                           "unpaired_release_positions": []}}]}
        context = {"local_name": name, "albums": [{"id": 900001, "title": "Tide", "tracks": _files(songs)}]}
        return artistless_decisions(context, outcome)["albums"][0]["state"]

    assert state() == "release"
    assert state(delta=5.0) == "unresolved", "one length off: the year has to agree"
    assert state(delta=5.0, signals=("durations", "track_count", "track_list", "year")) == "release"
    assert state(name="Ilse Marrow / Tomas Verrin") == "unresolved", "no side credited"


def test_titles_said_twice_pair_at_their_places_when_another_transfer_shifts_the_lengths():
    listed = [("Glass Harbour", 278), ("North Lantern Road", 181), ("Slow Ember", 257), ("Glass Harbour", 285),
              ("North Lantern Road", 181), ("Slow Ember", 257)]
    longer = [287, 187, 269, 293, 187, 268]
    release = {"media": [{"position": 1, "tracks": _listed(listed)}]}
    paired = pair_tracks(_files([(title, length) for (title, _), length in zip(listed, longer)]), release)
    assert paired["quality"] == "order_exact"
    assert [entry["release_position"] for entry in paired["pairing"]] == [1, 2, 3, 4, 5, 6]
    # A length far off its place is another song under that name.
    far = pair_tracks(_files([(title, length) for (title, _), length in zip(listed, [287, 187, 700, 293, 187, 268])]), release)
    assert len(far["pairing"]) < 6


def test_the_lengths_agree_when_every_song_fits_the_edition_chosen_after_another_was_compared():
    songs = [("Copper Tide", 200), ("Willow Stair", 240), ("Slow Ember", 305)]
    editions = {edition: {"id": edition, "status": "Official", "date": "1987", "media": [
        {"position": 1, "format": "CD", "tracks": _listed([(title, seconds + off) for title, seconds in songs])}]}
        for edition, off in (("first", 9), ("fitting", 0))}

    class Mirror:
        remaining = 100

        def call(self, method, *args, **_kwargs):
            if method == "release_group_editions":
                return {"classification": "complete", "releases": list(editions.values())}
            assert method == "lookup_release_tracklist", method
            return {"release": editions[args[0]]}

    def chosen(seconds):
        album = {"id": 900001, "title": "Tide", "tracks": _files([(title, seconds.get(title, length)) for title, length in songs])}
        result = {"release_group_mbid": "group", "release_mbid": "first", "signals": ["track_count", "track_list"]}
        _choose_edition(album, result, editions["first"], Mirror(), {}, {}, ("Mira Solane",))
        return result["release_mbid"], result["signals"]

    assert chosen({}) == ("fitting", ["durations", "track_count", "track_list"])
    assert "durations" not in chosen({"Slow Ember": 330})[1], "one song is off on every edition"


# Songs whose known lengths fit no track of the release --------------------------------------------

_SEASONS = [(f"Harbour Season {name}", length) for name, length in zip(
    ("One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve"),
    (200, 230, 260, 290, 320, 350, 380, 410, 440, 470, 500, 530))]


def _off(songs, changed):
    """``songs`` with those at the places of ``changed`` lasting that many seconds more, as another performance."""
    return [(title, seconds + changed.get(number, 0)) for number, (title, seconds) in enumerate(songs, 1)]


_OTHER_PERFORMANCE = {number: 700 + 97 * number ** 2 % 311 + 13 * number for number in range(4, 13)}


def _compared(files, listed):
    return release_signals({"title": "Harbour Seasons", "tracks": _files(files)}, {"tracks": _listed(listed)})


def test_a_release_is_refused_when_most_songs_of_known_length_fit_none_of_its_tracks():
    signals = _compared(_off(_SEASONS, _OTHER_PERFORMANCE), _SEASONS)
    assert {"lengths_refused", "tracks_differ"} <= signals and "track_list" not in signals
    decision = _decision({"id": 900001, "title": "Harbour Seasons", "tracks": _files(_SEASONS)}, {
        "title": "exact", "group": {"id": GROUP}, "signals": signals, "level": album_level("exact", signals),
        "release_id": NEAR, "disc": None})
    assert (decision["state"], decision["diagnostic"]) == ("unresolved", "tracks_differ")
    assert decision["signals"] == ["lengths_refused", "lengths_refused:9/12"]


def test_songs_off_by_one_common_speed_are_not_refused():
    slower = [(title, seconds * 1.325) for title, seconds in _SEASONS]
    slower[4] = (slower[4][0], 900)
    assert "lengths_refused" not in _compared(slower, _SEASONS)


def test_fewer_than_three_known_lengths_refuse_nothing():
    files = [(title, seconds if number <= 2 else 0) for number, (title, seconds) in enumerate(
        _off(_SEASONS, {1: 900, 2: 1200}), 1)]
    assert "lengths_refused" not in _compared(files, _SEASONS)


def test_exactly_half_of_the_songs_left_over_is_not_refused():
    half = {number: _OTHER_PERFORMANCE[number] for number in range(7, 13)}
    assert "lengths_refused" not in _compared(_off(_SEASONS, half), _SEASONS)
    assert "lengths_refused" in _compared(_off(_SEASONS, half | {6: 1700}), _SEASONS)


def test_a_song_whose_length_fits_a_track_titled_otherwise_is_not_left_over():
    crossed = [(title, seconds) for (title, _own), (_title, seconds) in zip(_SEASONS, reversed(_SEASONS))]
    assert "lengths_refused" not in _compared(crossed, _SEASONS)


def test_long_works_joining_several_tracks_are_not_refused():
    parts = [(f"Part {number}", seconds) for number, (_title, seconds) in enumerate(_SEASONS, 1)]
    whole = [("Harbour Seasons", sum(seconds for _title, seconds in parts))]
    assert "lengths_refused" not in _compared(whole, parts)


def test_another_edition_of_the_group_is_chosen_where_its_lengths_fit():
    files = _files(_off(_SEASONS, _OTHER_PERFORMANCE))
    mirror = _Mirror(_listed(_SEASONS), _listed(_off(_SEASONS, _OTHER_PERFORMANCE)))
    evidence = {"title": "exact", "group": {"id": GROUP}, "remote": {}, "signals": set(), "level": None,
                "release_id": None}
    _fetch_tracks(evidence, {"title": "Harbour Seasons", "tracks": files}, mirror)
    assert evidence["release_id"] == FITTING and "lengths_refused" not in evidence["signals"]
