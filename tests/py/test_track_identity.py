"""Track identity rules (Delivery 5): which recording a file is, sections by larger work, English names."""
from __future__ import annotations

import pytest

from music_app.services import track_identity_worker
from music_app.services.empty_local_album_retirement import ALBUM_CHILD_TABLES, CARRIED_TABLES
from music_app.services.track_identity import (
    at_shown_places,
    edition_identities,
    english_work_title,
    file_songs,
    outlives,
    release_identities,
    seeded_identity,
    song_title_key,
    tag_proposals,
    tagged_identities,
    title_can_infer,
    translated_title,
    wants_details,
    work_sections,
)


def test_the_tables_that_go_with_an_emptied_album_are_known_to_its_retirement():
    assert {"library.track_identity_albums", "library.track_identity_tag_requests"} <= ALBUM_CHILD_TABLES


def test_a_wish_for_an_albums_identity_tags_goes_with_its_files_to_the_album_that_takes_them():
    [carried] = [table for table in CARRIED_TABLES if table.table.startswith("library.track_identity_")]
    assert carried.table == "library.track_identity_tag_requests"
    # The table's one key is the album's id; the new album's own wish stays.
    assert carried.statement().endswith("on conflict (album_id) do nothing")


def track(track_id, title, number, seconds=200, disc=1):
    return {"id": track_id, "title": title, "disc_number": disc, "track_number": number, "duration_seconds": seconds}


def remote(position, title, seconds=200, medium=1, recording=None):
    return {"medium_position": medium, "track_position": position, "title": title, "length_ms": seconds * 1000,
            "recording_mbid": recording or f"rec-{medium}-{position}"}


def pair(track_id, number, position, **extra):
    return {"local_track_id": track_id, "disc_number": 1, "track_number": number, "release_disc": 1,
            "release_position": position, "joined": False, **extra}


EXACT = {"release_mbid": "rel", "match_quality": "order_exact", "disc_position": None, "track_pairing": []}


def test_a_position_alone_never_decides():
    tracks = [track(1, "Glass Harbour", 1), track(2, "Something Else", 2, seconds=90)]
    found = release_identities(tracks, EXACT, [remote(1, "Glass Harbour"), remote(2, "Paper Boats")])
    assert found[1]["recording_mbid"] == "rec-1-1" and found[1]["evidence"] == ["position", "title", "length"]
    assert "recording_mbid" not in found[2] and found[2]["reason"] == "title_conflict"


def test_another_artists_track_of_the_same_length_is_not_taken_by_its_length_alone():
    release = [{**remote(1, "Glass Harbour"), "artist_credit": "The Tin Sailors feat. Mara Lindqvist"},
               {**remote(2, "Paper Boats"), "artist_credit": "Paper Kites Club"}]

    def judged(title, artist):
        return release_identities([{**track(1, title, 1), "artist": artist}], EXACT, release)[1]

    # The file's artist is the one credited at another place of this release: it is that artist's track.
    other = judged("Track 01", "Paper Kites Club")
    assert other["reason"] == "credit_conflict" and "recording_mbid" not in other
    # A name the release credits nowhere proves nothing: a composer, another script, "Various Artists".
    assert judged("Track 01", "Johann Sebastian Bach")["evidence"] == ["position", "length"]
    assert judged("Track 01", "Various Artists")["recording_mbid"] == "rec-1-1"
    # A tag that shortens its own place's credit says nothing, though it is the whole credit of another place.
    shared = [release[0], {**release[1], "artist_credit": "The Tin Sailors"}]
    shortened = release_identities([{**track(1, "Track 01", 1), "artist": "The Tin Sailors"}], EXACT, shared)[1]
    assert shortened["recording_mbid"] == "rec-1-1"
    # The credited artists in their order are evidence; a tag that shortens the credit says nothing either way.
    assert judged("Track 01", "Tin Sailors, The; Mara Lindqvist").get("reason") is None
    assert judged("Track 01", "The Tin Sailors & Mara Lindqvist")["evidence"] == ["position", "length", "artist"]
    assert judged("Track 01", "The Tin Sailors")["evidence"] == ["position", "length"]
    assert judged("Track 01", "")["evidence"] == ["position", "length"]
    # A title that agrees is proof whatever the file's artist tag says.
    assert judged("Glass Harbour", "Paper Kites Club")["recording_mbid"] == "rec-1-1"


def test_a_files_isrc_names_the_recording_at_its_place_where_title_and_length_did_not():
    release = [{**remote(1, "Glass Harbour"), "isrcs": ["GBAAA9400017", "USAAA9400017"]}, remote(2, "Paper Boats")]
    tracks = [track(1, "Glass Harbour", 1, seconds=420), track(2, "Something Else", 2, seconds=90)]
    results = release_identities(tracks, EXACT, release)
    assert [results[key]["reason"] for key in (1, 2)] == ["length_conflict", "title_conflict"]

    settled = tagged_identities(tracks, results, {1: {"isrc": "gb-aaa-94-00017"}, 2: {"isrc": "GBAAA9400017"}}, release)
    assert settled == {1: {"recording_mbid": "rec-1-1", "evidence": ["position", "title", "isrc"], "release_mbid": "rel",
                           "release_disc": 1, "release_position": 1}}
    # A corrected title that proved nothing is no part of the proof the ISRC gives.
    corrected = [{**track(2, "Wrong Name", 2, seconds=90), "shown_title": "Paper Boats"}]
    doubted = release_identities(corrected, {**EXACT, "track_pairing": [pair(2, 2, 2)]}, release)
    assert doubted[2]["evidence"] == ["pairing", "corrected_title"]
    isrcs = [release[0], {**release[1], "isrcs": ["GBAAA9400018"]}]
    assert tagged_identities(corrected, doubted, {2: {"isrc": "GBAAA9400018"}}, isrcs)[2]["evidence"] == ["pairing", "isrc"]
    # Another ISRC proves nothing, and takes nothing from a track its title and length already proved.
    assert tagged_identities(tracks, results, {1: {"isrc": "FRZZZ0000001"}}, release) == {}
    proved = release_identities([track(1, "Glass Harbour", 1)], EXACT, release)
    assert tagged_identities([track(1, "Glass Harbour", 1)], proved, {1: {"isrc": "FRZZZ0000001"}}, release) == {}


def test_an_embedded_recording_id_is_a_seed_only_where_title_or_length_agree_with_it():
    one, two = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
    release = [remote(1, "Glass Harbour", recording=one), remote(2, "Paper Boats", seconds=320, recording=two)]
    # The file sits at another place than its recording: its tags were written from another edition.
    tracks = [track(1, "Paper Boats", 1, seconds=320)]
    results = release_identities(tracks, EXACT, release)
    assert results[1]["reason"] == "title_conflict"
    settled = tagged_identities(tracks, results, {1: {"musicbrainz_recording_id": two.upper()}}, release)
    assert settled[1] == {"recording_mbid": two, "evidence": ["embedded_id", "title", "length"], "release_mbid": "rel",
                          "release_disc": 1, "release_position": 2}
    # An id whose recording has another title and another length is contradicted: it decides nothing.
    wrong = [track(1, "Something Else", 1, seconds=90)]
    assert tagged_identities(wrong, release_identities(wrong, EXACT, release),
                             {1: {"musicbrainz_recording_id": two}}, release) == {}
    # A file of several songs is never one recording, whatever its tags say.
    assert tagged_identities(tracks, {1: {"reason": "joined_track", "evidence": []}},
                             {1: {"musicbrainz_recording_id": two}}, release) == {}


def test_a_recording_named_only_by_the_files_tag_needs_its_title_and_its_length():
    recording = {"mbid": "rec-9", "title": "Glass Harbour (live)", "length_ms": 200_000}
    assert seeded_identity(track(1, "Glass Harbour", 1), recording) == {
        "recording_mbid": "rec-9", "evidence": ["embedded_id", "title", "length"], "release_mbid": None,
        "release_disc": None, "release_position": None}
    assert seeded_identity(track(1, "Glass Harbour", 1, seconds=260), recording) is None
    assert seeded_identity(track(1, "Paper Boats", 1), recording) is None


def test_a_retitled_file_keeps_its_place_by_its_length():
    found = release_identities([track(1, "Track 01", 1)], EXACT, [remote(1, "Glass Harbour")])
    assert found[1]["recording_mbid"] == "rec-1-1" and "title" not in found[1]["evidence"]


def test_another_edit_of_the_same_title_is_not_the_recording():
    found = release_identities([track(1, "Glass Harbour", 1, seconds=420)], EXACT, [remote(1, "Glass Harbour")])
    assert found[1]["reason"] == "length_conflict"


@pytest.mark.parametrize("seconds, reason", [(612, None), (615, None), (616, "length_conflict"), (630, "length_conflict")])
def test_a_titled_song_may_be_a_few_seconds_off_and_never_thirty_however_long_it_is(seconds, reason):
    found = release_identities([track(1, "Glass Harbour", 1, seconds=seconds)], EXACT,
                               [remote(1, "Glass Harbour", seconds=600)])
    assert found[1].get("reason") == reason and bool(found[1].get("recording_mbid")) == (reason is None)


def test_two_discs_a_remaster_s_title_and_one_title_twice_each_find_their_own_recording():
    discs = release_identities([track(1, "Glass Harbour", 1), track(2, "Paper Boats", 1, disc=2)], EXACT,
                               [remote(1, "Glass Harbour"), remote(1, "Paper Boats", medium=2)])
    assert [discs[number]["recording_mbid"] for number in (1, 2)] == ["rec-1-1", "rec-2-1"]
    remaster = release_identities([track(1, "Glass Harbour (2011 Remaster)", 1)], EXACT, [remote(1, "Glass Harbour")])
    assert remaster[1]["recording_mbid"] == "rec-1-1" and "title" in remaster[1]["evidence"]
    twice = release_identities([track(1, "Glass Harbour", 1), track(2, "Glass Harbour", 2, seconds=320)], EXACT,
                               [remote(1, "Glass Harbour"), remote(2, "Glass Harbour", seconds=320)])
    assert [twice[number]["recording_mbid"] for number in (1, 2)] == ["rec-1-1", "rec-1-2"]


def test_a_bonus_file_the_release_lacks_and_a_track_with_a_hidden_song_are_no_recording():
    paired = {**EXACT, "match_quality": "extra_local", "track_pairing": [pair(1, 1, 1)]}
    found = release_identities([track(1, "Glass Harbour", 1), track(2, "Bonus Song", 2)], paired, [remote(1, "Glass Harbour")])
    assert found[1]["recording_mbid"] == "rec-1-1" and found[2]["reason"] == "not_on_release"
    # The release's last track runs on into a hidden song; the file holds the titled song alone.
    hidden = release_identities([track(1, "Glass Harbour", 1)], EXACT, [remote(1, "Glass Harbour", seconds=600)])
    assert hidden[1]["reason"] == "length_conflict" and "recording_mbid" not in hidden[1]


def test_a_reordered_album_follows_its_stored_pairs():
    decision = {**EXACT, "match_quality": "reordered", "track_pairing": [pair(1, 1, 2), pair(2, 2, 1)]}
    found = release_identities([track(1, "Paper Boats", 1), track(2, "Glass Harbour", 2)], decision,
                               [remote(1, "Glass Harbour"), remote(2, "Paper Boats")])
    assert (found[1]["recording_mbid"], found[2]["recording_mbid"]) == ("rec-1-2", "rec-1-1")


def test_unpaired_joined_and_unclear_files_say_why():
    decision = {**EXACT, "track_pairing": [pair(1, 1, 1, joined="merged"), pair(2, 2, 2)]}
    tracks = [track(1, "Glass Harbour", 1), track(2, "Paper Boats", 2), track(3, "Extra", 3)]
    release = [remote(1, "Glass Harbour / Hidden"), remote(2, "Paper Boats")]
    found = release_identities(tracks, decision, release)
    assert [found[key].get("reason") for key in (1, 2, 3)] == ["joined_track", None, "not_on_release"]
    unclear = release_identities(tracks, {**decision, "match_quality": "ambiguous"}, release)
    assert unclear[2]["recording_mbid"] == "rec-1-2" and unclear[3]["reason"] == "position_unclear"


def test_a_corrected_title_proves_a_recording_except_on_the_release_it_came_from():
    # Eight seconds apart: too far to agree by length alone, near enough for the same title.
    release = [remote(1, "Glass Harbour")]
    corrected = {**track(1, "Wrong Name", 1, seconds=208), "shown_title": "Glass Harbour"}
    same_source = release_identities([corrected], EXACT, release)[1]
    assert same_source["reason"] == "title_conflict"
    elsewhere = release_identities([{**corrected, "corrected_elsewhere": True}], EXACT, release)[1]
    assert (elsewhere["recording_mbid"], elsewhere["evidence"]) == ("rec-1-1", ["position", "corrected_title"])

    # That proof holds while the correction stands, whoever gives it now, and ends with it.
    known = stored(evidence=elsewhere["evidence"], matched_seconds=208)
    assert outlives(known, same_source, corrected) is True
    undone = release_identities([{**corrected, "shown_title": "Wrong Name"}], EXACT, release)[1]
    assert outlives(known, undone, corrected) is False
    assert outlives(known, {"reason": "album_undecided"}, corrected) is True


def test_a_corrected_title_counts_among_undecided_editions_only_from_another_source():
    editions = [{"id": "rel", "media": [{"position": 1, "tracks": [
        {"position": 1, "title": "Glass Harbour", "length": 200_000, "recording_id": "rec"}]}]}]
    corrected = {**track(1, "Wrong Name", 1), "shown_title": "Glass Harbour"}
    undecided = edition_identities([corrected], editions)[1]
    assert undecided["reason"] == "edition_undecided"
    found = edition_identities([{**corrected, "corrected_elsewhere": True}], editions)[1]
    assert found["recording_mbid"] == "rec" and found["evidence"] == ["every_edition", "corrected_title", "length"]
    assert outlives(stored(evidence=found["evidence"]), undecided, corrected) is False


@pytest.mark.parametrize("signal, files", [("whole_release_in_one_file", 1), ("release_in_several_files", 2)])
def test_a_file_of_several_songs_is_no_one_recording_until_its_sheet_makes_it_its_songs(signal, files):
    release = [remote(number, f"Song {number}") for number in range(1, 5)]
    decision = {**EXACT, "signals": ["durations", signal]}
    # Titled as the release's first song, which a title track is.
    long_files = [track(number, "Song 1", number, seconds=800 // files) for number in range(1, files + 1)]
    found = release_identities(long_files, decision, release)
    assert {answer["reason"] for answer in found.values()} == {"joined_track"} and len(found) == files
    songs = [track(10 + number, f"Song {number}", number) for number in range(1, 5)]
    found = release_identities(songs, decision, release)
    assert [found[10 + number]["recording_mbid"] for number in range(1, 5)] == [f"rec-1-{n}" for n in range(1, 5)]


def test_the_songs_inside_one_file_are_the_releases_tracks_laid_end_to_end():
    release = [remote(2, "Paper Boats", seconds=150), remote(1, "Glass Harbour", seconds=250), remote(3, "Low Tide")]
    decision = {**EXACT, "signals": ["whole_release_in_one_file"]}
    songs = file_songs([track(7, "Glass Harbour", 1, seconds=601)], decision, release)
    assert [(song["ordinal"], song["title"], song["start_seconds"], song["seconds"], song["recording_mbid"])
            for song in songs[7]] == [(1, "Glass Harbour", 0, 250, "rec-1-1"), (2, "Paper Boats", 250, 150, "rec-1-2"),
                                      (3, "Low Tide", 400, 200, "rec-1-3")]
    assert {song["release_mbid"] for song in songs[7]} == {EXACT["release_mbid"]}
    assert file_songs([track(7, "Glass Harbour", 1, seconds=601)], EXACT, release) == {}, "only on the matcher's word"
    assert file_songs([track(7, "Glass Harbour", 1, seconds=601)], decision, [*release[:2], remote(3, "Low Tide", seconds=0)]) == {}


def test_an_album_that_is_one_disc_of_its_release_holds_that_discs_songs_only():
    release = [remote(1, "Glass Harbour", medium=1), remote(2, "Paper Boats", medium=1),
               remote(1, "Low Tide", medium=2), remote(2, "Salt Road", medium=2)]
    decision = {**EXACT, "signals": ["whole_release_in_one_file"], "disc_position": 2}
    songs = file_songs([track(7, "Disc Two", 1, seconds=400)], decision, release)
    assert [(song["release_disc"], song["title"], song["start_seconds"]) for song in songs[7]] == [
        (2, "Low Tide", 0), (2, "Salt Road", 200)]


def test_a_few_long_files_each_take_the_tracks_that_add_up_to_them():
    release = [remote(number, f"Song {number}", seconds=seconds) for number, seconds in enumerate((250, 150, 200, 300, 100), 1)]
    decision = {**EXACT, "signals": ["release_in_several_files"]}
    sides = [track(1, "Side A", 1, seconds=401), track(2, "Side B", 2, seconds=598)]
    songs = file_songs(sides, decision, release)
    assert [[song["release_position"] for song in songs[key]] for key in (1, 2)] == [[1, 2], [3, 4, 5]]
    assert [song["start_seconds"] for song in songs[2]] == [0, 200, 500]
    # Files that do not add up name no songs.
    assert file_songs([sides[0], track(2, "Side B", 2, seconds=500)], decision, release) == {}


def test_files_sharing_a_place_are_not_told_apart_by_it():
    decision = {**EXACT, "track_pairing": [{**pair(None, 1, 1), "local_track_id": None}]}
    found = release_identities([track(1, "Glass Harbour", 1), track(2, "Glass Harbour", 1)], decision,
                               [remote(1, "Glass Harbour")])
    assert {row.get("recording_mbid") for row in found.values()} == {None}


def test_an_undecided_edition_gives_only_recordings_every_edition_shares():
    def edition(mbid, second):
        return {"id": mbid, "media": [{"position": 1, "tracks": [
            {"position": 1, "title": "Glass Harbour", "length": 200000, "recording_id": "same"},
            {"position": 2, "title": "Paper Boats", "length": 200000, "recording_id": second}]}]}

    found = edition_identities([track(1, "Glass Harbour", 1), track(2, "Paper Boats", 2)],
                               [edition("one", "early"), edition("two", "late")])
    assert found[1]["recording_mbid"] == "same"
    assert found[2]["reason"] == "edition_undecided"


def stored(**changes):
    return {"state": "matched", "decision_source": "automatic", "recording_mbid": "rec-1-1", "release_mbid": "rel",
            "matched_seconds": 200, **changes}


@pytest.mark.parametrize("existing, result, seconds, stays", [
    (stored(), {"reason": "album_undecided"}, 200, True),
    (stored(), {"reason": "provider_unavailable"}, 200, True),
    (stored(), {"reason": "title_conflict", "release_mbid": "rel"}, 200, True),
    (stored(), {"reason": "not_on_release", "release_mbid": "another"}, 200, False),
    (stored(), {"reason": "album_undecided"}, 310, False),
    (stored(), {"recording_mbid": "rec-1-2"}, 200, False),
    (stored(decision_source="manual"), {"recording_mbid": "rec-1-2"}, 310, True),
    (None, {"reason": "album_undecided"}, 200, False),
    ({"state": "unresolved"}, {"reason": "album_undecided"}, 200, False),
    # What an outage cannot say: why a file had no recording.
    ({"state": "unresolved", "reason": "title_conflict"}, {"reason": "provider_unavailable"}, 200, True),
    ({"state": "unresolved", "reason": "title_conflict"}, {"recording_mbid": "rec-1-1"}, 200, False),
    ({"state": "unresolved", "reason": "title_conflict"}, {"reason": "mirror_catching_up"}, 200, True),
    ({"state": "unresolved", "reason": "title_conflict"}, {"reason": "provider_exhausted"}, 200, True),
    # An outage that lasts is said to have lasted.
    ({"state": "unresolved", "reason": "provider_unavailable"}, {"reason": "provider_exhausted"}, 200, False),
    (stored(), {"reason": "mirror_catching_up"}, 200, True),
    # While MusicBrainz does not answer nothing is taken away, a changed file's match included.
    (stored(), {"reason": "provider_unavailable"}, 310, True),
    # Another artist's track at the place is an answer about the file: the match by place and length goes.
    (stored(), {"reason": "credit_conflict", "release_mbid": "rel"}, 200, False),
    # A recording the file's own tag named is not asked about again because the album's release disagrees.
    (stored(evidence=["embedded_id", "title", "length"], release_mbid=None),
     {"reason": "title_conflict", "release_mbid": "rel"}, 200, True),
    (stored(evidence=["embedded_id", "title", "length"], release_mbid=None),
     {"reason": "title_conflict", "release_mbid": "rel"}, 310, False),
    # The file was read again: it stays while its tag still names that recording, and goes with a tag that was
    # corrected or removed.
    (stored(evidence=["embedded_id", "title", "length"], release_mbid=None),
     {"reason": "album_undecided", "tag_recording": "rec-1-1"}, 200, True),
    (stored(evidence=["embedded_id", "title", "length"], release_mbid=None),
     {"reason": "album_undecided", "tag_recording": "rec-9-9"}, 200, False),
    (stored(evidence=["embedded_id", "title", "length"], release_mbid=None),
     {"reason": "album_undecided", "tag_recording": ""}, 200, False),
    (stored(evidence=["embedded_id", "title", "length"], release_mbid=None, decision_source="manual"),
     {"reason": "album_undecided", "tag_recording": ""}, 200, True),
    (stored(), {"reason": "provider_exhausted"}, 200, True),
])
def test_what_a_stored_identity_outlives(existing, result, seconds, stays):
    assert outlives(existing, result, track(1, "Glass Harbour", 1, seconds=seconds)) is stays


def movements():
    tracks = [track(number, f"Movement {number}", number) for number in range(1, 6)]
    works = {1: "a1", 2: "a2", 3: "b1", 4: "b2", 5: "song"}
    parents = {"a1": ["a"], "a2": ["a"], "b1": ["b"], "b2": ["b"], "a": ["cycle"], "b": ["cycle"]}
    titles = {"a": "Symphony in Blue", "b": "Harbour Suite", "cycle": "The Cycle"}
    return tracks, works, parents, titles


def test_movements_render_under_their_nearest_shared_work():
    assert work_sections(*movements()) == {1: "Symphony in Blue", 2: "Symphony in Blue", 3: "Harbour Suite",
                                           4: "Harbour Suite"}


def test_a_track_of_several_parts_stands_under_the_work_they_all_belong_to():
    tracks, works, parents, titles = movements()
    # Track 2 runs two movements of the symphony together; track 4 joins a movement of each of the two works.
    joined = {**works, 2: ["a2", "a3"], 4: ["b2", "a1"]}
    assert work_sections(tracks, joined, {**parents, "a3": ["a"]}, titles) == {
        1: "Symphony in Blue", 2: "Symphony in Blue", 3: "The Cycle", 4: "The Cycle"}
    # A medley of whole songs belongs under none of them.
    assert work_sections(tracks, {**works, 2: ["a2", "song"]}, parents, titles) == {3: "Harbour Suite", 4: "Harbour Suite"}


def test_sections_follow_the_order_corrections_show_the_tracks_in():
    tracks = [{**track(number, title, number), "track_key": f"key-{number}"}
              for number, title in enumerate(("One", "Song", "Two"), start=1)]
    works, parents, titles = {1: "a1", 3: "a2"}, {"a1": ["a"], "a2": ["a"]}, {"a": "Symphony in Blue"}
    assert work_sections(tracks, works, parents, titles) == {}
    swapped = [{"field": "track_number", "disc_number": 1, "track_number": 2, "proposed_value": "3", "track_key": "key-2"},
               {"field": "track_number", "disc_number": 1, "track_number": 3, "proposed_value": "2", "track_key": None}]
    placed = at_shown_places(tracks, swapped)
    assert [(row["id"], row["disc_number"], row["track_number"]) for row in placed] == [(1, 1, 1), (2, 1, 3), (3, 1, 2)]
    assert work_sections(placed, works, parents, titles) == {1: "Symphony in Blue", 3: "Symphony in Blue"}
    # A flat album shown as two discs: the second disc's numbers start again and stay apart from the first's.
    second = [{"field": field, "disc_number": 1, "track_number": 3, "proposed_value": value, "track_key": "key-3"}
              for field, value in (("disc_number", "2"), ("track_number", "1"), ("title", "9"))]
    assert [(row["disc_number"], row["track_number"]) for row in at_shown_places(tracks, second)] == [(1, 1), (1, 2), (2, 1)]
    assert at_shown_places(tracks, []) == tracks


def test_a_lone_part_has_no_section_and_an_album_of_one_work_has_none():
    tracks, works, parents, titles = movements()
    assert work_sections(tracks, {1: "a1", 3: "b1"}, {"a1": ["a"], "b1": ["b"]}, titles) == {}
    assert work_sections(tracks[:2], works, parents, titles) == {}


def test_parts_apart_or_on_another_disc_do_not_join():
    tracks = [track(1, "One", 1), track(2, "Song", 2), track(3, "Two", 3), track(4, "Three", 1, disc=2)]
    assert work_sections(tracks, {1: "a1", 3: "a2", 4: "a3"}, {key: ["a"] for key in ("a1", "a2", "a3")},
                         {"a": "Symphony in Blue"}) == {}


def test_a_circle_of_works_ends():
    tracks, _works, _parents, titles = movements()
    assert work_sections(tracks[:3], {1: "a1", 2: "a2"}, {"a1": ["a"], "a2": ["a"], "a": ["a1"]}, titles) \
        == {1: "Symphony in Blue", 2: "Symphony in Blue"}


def test_song_title_keys_drop_the_version_and_keep_the_part():
    assert song_title_key("Glass Harbour (Live at the Pier, 1999)") == song_title_key("Glass Harbour - 2011 Remaster") \
        == song_title_key("glass harbour") == "glass harbour"
    assert song_title_key("Suite (Part II)") != song_title_key("Suite (Part I)")
    assert song_title_key("(Live)") == "live"
    assert not title_can_infer(song_title_key("Intro")) and not title_can_infer("") and title_can_infer("glass harbour")


def alias(name, locale="en", primary=False, **extra):
    return {"name": name, "locale": locale, "primary": primary, **extra}


def test_english_names_come_from_musicbrainz_aliases_only():
    aliases = [alias("Glass", locale="de"), alias("The Glass Harbor"), alias("Glass Harbour", primary=True)]
    assert english_work_title("Der gläserne Hafen", ["deu"], aliases) == "Glass Harbour"
    assert english_work_title("Glass Harbour", ["eng"], [alias("Glass Haven")]) is None
    assert english_work_title("Glass Harbour", ["deu"], [alias("glass harbour")]) is None
    assert english_work_title("Hafen", ["deu"], None) is None
    assert translated_title("Der gläserne Hafen", {"english_title": "Glass Harbour"}) == "Glass Harbour"
    assert translated_title("Glass Harbour", {"english_title": "Glass Harbour"}) is None


def test_only_works_that_can_name_or_group_a_track_are_read_unasked():
    assert wants_details({"title": "Hafen", "languages": ["deu"]}, is_parent=False)
    assert wants_details({"title": "港", "languages": []}, is_parent=False)
    assert wants_details({"title": "Symphony", "languages": ["zxx"]}, is_parent=True)
    assert not wants_details({"title": "Don’t Go", "languages": ["eng"]}, is_parent=False)
    assert not wants_details({"title": "Largo", "languages": ["zxx"]}, is_parent=False)


def identified(track_id, number, disc=1, **extra):
    return {"track_id": track_id, "disc_number": disc, "track_number": number, "recording_id": "rec", "work_id": "work",
            "composer": "Ada North", "lyricist": None, **extra}


def test_tag_proposals_fill_or_correct_ids_and_only_fill_credits():
    rows = tag_proposals([identified(1, 1), identified(2, 2)], {
        1: {}, 2: {"musicbrainz_recording_id": "REC", "musicbrainz_work_id": "old", "composer": "A. North"}})
    assert [(row["track_number"], row["field"], row["current_value"], row["proposed_value"]) for row in rows] == [
        (1, "recording_id", "", "rec"), (1, "work_id", "", "work"), (1, "composer", "", "Ada North"),
        (2, "work_id", "old", "work")]
    assert not any(row["chosen"] for row in rows)
    assert all(row["chosen"] for row in tag_proposals([identified(1, 1, chosen=True)], {1: {}}))


def test_tag_proposals_never_name_a_rating_and_never_read_a_loose_copy():
    from music_app.services.loose_album_scope import LOOSE_FILE_SQL
    from music_app.services.track_identity_postgres import _TAG_TRACKS_SQL

    rows = tag_proposals([{**identified(1, 1), "rating": "5"}], {1: {"rating": "1", "album_rating": "2"}})
    assert {row["field"] for row in rows} <= {"recording_id", "work_id", "composer", "lyricist"}
    assert f"and not ({LOOSE_FILE_SQL})" in _TAG_TRACKS_SQL


def test_tag_proposals_leave_out_unread_unnumbered_and_shared_places():
    tracks = [identified(1, 1), identified(2, 1), identified(3, 0), identified(4, 4)]
    assert tag_proposals(tracks, {1: {}, 2: {}, 3: {}}) == []


def test_a_works_own_answer_replaces_what_it_says_of_itself_and_keeps_its_movements_links():
    """Without a database only the statements can be read: the answer's relations are stored again, and no
    statement removes a movement's link to the work (the Postgres tests show the rows)."""
    from datetime import datetime, timezone

    from music_app.services.track_identity_postgres import TrackIdentityPostgresRepository

    class Connection:
        def __init__(self):
            self.statements = []

        def __enter__(self):
            return self

        def __exit__(self, *_error):
            return False

        def execute(self, sql, params=None):
            self.statements.append((" ".join(str(sql).split()), params))
            return self

        def fetchall(self):
            return []

    connection = Connection()
    repository = TrackIdentityPostgresRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
                                                 connect=lambda _url: connection)
    repository.store_work(work_mbid="symphony", observed_at=datetime(2026, 12, 24, tzinfo=timezone.utc), answer={
        "classification": "complete", "canonical_mbid": "symphony", "works": [], "work_relations": []})

    removed = [sql for sql, _params in connection.statements
               if sql.startswith("delete from integration.musicbrainz_work_relations")]
    assert removed == ["delete from integration.musicbrainz_work_relations where work_mbid = %(mbid)s::uuid"
                       " or (related_mbid = %(mbid)s::uuid and relation <> 'part_of')"]
    assert any("insert into integration.musicbrainz_work_relations" in sql for sql, _params in connection.statements)


@pytest.mark.parametrize("state, classification, failures, expected, reason, retried", [
    ("release", "complete", 0, ("rel", "asked"), None, False),
    # A release MusicBrainz named and does not know: its mirror is catching up, until the last attempt says otherwise.
    ("release", "not_found", 0, ("rel", "failed"), "mirror_catching_up", True),
    ("release", "not_found", 5, ("rel", "asked"), "release_missing", False),
    ("release", "invalid_request", 0, ("rel", "asked"), "release_missing", False),
    ("release", "provider_unavailable", 0, ("rel", "failed"), "provider_unavailable", True),
    ("release", "provider_unavailable", 5, ("rel", "failed"), "provider_exhausted", False),
    ("unresolved", "complete", 0, None, "album_undecided", False),
])
def test_the_reader_says_what_became_of_its_look_for_the_decided_release(monkeypatch, state, classification, failures,
                                                                         expected, reason, retried):
    class Repository:
        kept: list[dict[str, object]] = []

        def claim_album(self, *, now):
            return {"album_id": 1, "failure_count": failures, "in_backfill": False}

        def load_album(self, album_id, *, now):
            return {"tracks": [track(1, "Glass Harbour", 1)], "release_recordings": None, "decision": {
                "state": state, "release_mbid": "rel" if state == "release" else None, "track_pairing": []}}

        def finish_album(self, claim, **stored_):
            self.kept.append(stored_)

        def track_paths(self, track_ids):
            return {}

        def fold_marks(self, *, now):
            return 0

        def tell_title_languages(self):
            return False

        def tag_proposal_tracks(self, album_id):
            return []

        def store_tag_proposals(self, album_id, rows, *, observed_at):
            assert rows == []

    monkeypatch.setattr(track_identity_worker, "lookup_release_recordings",
                        lambda _client, _mbid: {"classification": classification, "tracks": [], "recordings": []})
    monkeypatch.setattr(track_identity_worker, "release_identities", lambda *_args: {})
    monkeypatch.setattr(track_identity_worker, "file_songs", lambda *_args: {})
    repository = Repository()
    repository.kept = []
    track_identity_worker.TrackIdentityProcessor(repository=repository, client=None).process_next(worker_id="t")
    assert repository.kept[0]["release_read"] == expected and repository.kept[0]["retry"] is retried
    assert [result.get("reason") for result in repository.kept[0]["results"].values()] == ([reason] if reason else [])


class TaggedAlbums:
    """One album without a release decision: nothing but the files' own tags can name its recordings."""

    def __init__(self, tracks, paths):
        self.tracks, self.paths, self.kept = tracks, paths, []

    def claim_album(self, *, now):
        return {"album_id": 1, "failure_count": 0, "in_backfill": False}

    def load_album(self, album_id, *, now):
        return {"tracks": self.tracks, "release_recordings": None, "decision": None}

    def track_paths(self, track_ids):
        return {track_id: self.paths[track_id] for track_id in track_ids if track_id in self.paths}

    def finish_album(self, claim, **kept):
        self.kept.append(kept)

    def fold_marks(self, *, now):
        return 0

    def tell_title_languages(self):
        return False

    def tag_proposal_tracks(self, album_id):
        return []

    def store_tag_proposals(self, album_id, rows, *, observed_at):
        assert rows == []


def test_a_tagged_file_of_an_undecided_album_gets_the_recording_its_tag_names(monkeypatch):
    asked, read = [], []
    tags = {"one.flac": {"musicbrainz_recording_id": "11111111-1111-4111-8111-111111111111", "isrc": ""},
            "two.flac": {"musicbrainz_recording_id": "", "isrc": ""}}

    def read_tags(path, fields):
        read.append((path.name, sorted(fields)))
        if path.name == "gone.flac":
            raise OSError("unreadable")
        return tags[path.name]

    def lookup(_client, mbid):
        asked.append(mbid)
        return {"classification": "complete", "recording_mbid": mbid,
                "recordings": [{"mbid": mbid, "title": "Glass Harbour", "length_ms": 200_000, "works_read": True}]}

    monkeypatch.setattr(track_identity_worker, "lookup_recording", lookup)
    # The owner's own choice is never looked at again, so its file is not opened.
    chosen = {**track(4, "Chosen", 4), "state": "matched", "decision_source": "manual", "recording_mbid": "rec-4"}
    repository = TaggedAlbums([track(1, "Glass Harbour", 1), track(2, "Paper Boats", 2), track(3, "Lost", 3), chosen],
                              {1: "one.flac", 2: "two.flac", 3: "gone.flac", 4: "four.flac"})
    track_identity_worker.TrackIdentityProcessor(repository=repository, client=None, read_tags=read_tags).process_next(
        worker_id="t")

    kept = repository.kept[0]
    assert kept["results"][1] == {"recording_mbid": "11111111-1111-4111-8111-111111111111",
                                  "evidence": ["embedded_id", "title", "length"], "release_mbid": None,
                                  "release_disc": None, "release_position": None}
    assert [kept["results"][key]["reason"] for key in (2, 3, 4)] == ["album_undecided"] * 3
    assert asked == ["11111111-1111-4111-8111-111111111111"] and len(kept["found"]) == 1
    assert kept["retry"] is False
    assert read == [(name, ["isrc", "musicbrainz_recording_id"]) for name in ("one.flac", "two.flac", "gone.flac")]


def test_a_recording_a_files_tag_named_is_worked_out_again_once_that_tag_is_removed(monkeypatch):
    one = "11111111-1111-4111-8111-111111111111"
    monkeypatch.setattr(track_identity_worker, "lookup_recording", lambda _client, mbid: {"classification": "not_found"})
    named = {"state": "matched", "decision_source": "automatic", "recording_mbid": one, "matched_seconds": 200,
             "evidence": ["embedded_id", "title", "length"], "release_mbid": None}
    tracks = [{**track(1, "Glass Harbour", 1), **named}, {**track(2, "Paper Boats", 2), **named, "decision_source": "manual"}]
    opened = []

    def read_tags(path, _fields):
        opened.append(path.name)
        return {"musicbrainz_recording_id": "", "isrc": ""}

    repository = TaggedAlbums(tracks, {1: "one.flac", 2: "two.flac"})
    track_identity_worker.TrackIdentityProcessor(
        repository=repository, client=None, read_tags=read_tags).process_next(worker_id="t")
    results = repository.kept[0]["results"]
    # The file is opened although its match would have stayed; the owner's choice is never looked at.
    assert opened == ["one.flac"]
    assert not outlives(tracks[0], results[1], tracks[0]) and outlives(tracks[1], results[2], tracks[1])


def test_one_recording_named_by_several_files_is_asked_about_once_and_an_outage_is_asked_again(monkeypatch):
    asked = []
    one, two = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"

    def lookup(_client, mbid):
        asked.append(mbid)
        if mbid == two:
            return {"classification": "provider_unavailable"}
        return {"classification": "complete", "recording_mbid": mbid,
                "recordings": [{"mbid": mbid, "title": "Glass Harbour", "length_ms": 200_000, "works_read": True}]}

    monkeypatch.setattr(track_identity_worker, "lookup_recording", lookup)
    tags = {"one.flac": {"musicbrainz_recording_id": one, "isrc": ""}, "two.flac": {"musicbrainz_recording_id": one, "isrc": ""},
            "three.flac": {"musicbrainz_recording_id": two, "isrc": ""}}
    repository = TaggedAlbums([track(1, "Glass Harbour", 1), track(2, "Glass Harbour", 2), track(3, "Paper Boats", 3)],
                              {1: "one.flac", 2: "two.flac", 3: "three.flac"})
    track_identity_worker.TrackIdentityProcessor(
        repository=repository, client=None, read_tags=lambda path, _fields: tags[path.name]).process_next(worker_id="t")
    kept = repository.kept[0]
    assert asked == [one, two] and len(kept["found"]) == 1
    assert [kept["results"][key].get("recording_mbid") for key in (1, 2, 3)] == [one, one, None]
    # The recording MusicBrainz did not answer about is asked for again later.
    assert kept["retry"] is True


def test_a_files_isrc_is_looked_up_on_the_release_once_and_only_when_a_track_is_in_doubt(monkeypatch):
    asked = []
    release = [remote(1, "Glass Harbour"), remote(2, "Paper Boats")]

    def lookup(_client, mbid):
        asked.append(mbid)
        return {"classification": "complete", "release_mbid": mbid, "recordings": [],
                "tracks": [{**release[0], "isrcs": ["GBAAA9400017"]}, release[1]]}

    monkeypatch.setattr(track_identity_worker, "lookup_release_recordings", lookup)

    def run(tracks, tags, stored=None):
        repository = TaggedAlbums(tracks, {1: "one.flac", 2: "two.flac"})
        repository.load_album = lambda album_id, *, now: {
            "tracks": tracks, "release_recordings": stored or release,
            "decision": {**EXACT, "state": "release", "signals": []}}
        track_identity_worker.TrackIdentityProcessor(
            repository=repository, client=None, read_tags=lambda path, fields: tags[path.name]).process_next(worker_id="t")
        return repository.kept[0]

    # The stored release names no ISRCs: it is read again, once, for the file in doubt.
    doubt = run([track(1, "Glass Harbour", 1, seconds=420), track(2, "Paper Boats", 2)],
                {"one.flac": {"isrc": "GBAAA9400017", "musicbrainz_recording_id": ""}})
    assert doubt["results"][1]["recording_mbid"] == "rec-1-1" and doubt["results"][1]["evidence"][-1] == "isrc"
    assert asked == ["rel"] and len(doubt["found"]) == 1
    # A release stored with its ISRCs is not read again: they are in its rows, and so is their absence.
    asked.clear()
    kept = run([track(1, "Glass Harbour", 1, seconds=420), track(2, "Paper Boats", 2)],
               {"one.flac": {"isrc": "GBAAA9400017", "musicbrainz_recording_id": ""}},
               stored=[{**release[0], "isrcs": ["GBAAA9400017"]}, {**release[1], "isrcs": []}])
    assert kept["results"][1]["recording_mbid"] == "rec-1-1" and asked == [] and kept["found"] == []
    none = run([track(1, "Glass Harbour", 1, seconds=420), track(2, "Paper Boats", 2)],
               {"one.flac": {"isrc": "GBAAA9400017", "musicbrainz_recording_id": ""}},
               stored=[{**row, "isrcs": []} for row in release])
    assert none["results"][1]["reason"] == "length_conflict" and asked == []
    # MusicBrainz does not answer that read: the file is not called a conflict, and the album is asked again.
    monkeypatch.setattr(track_identity_worker, "lookup_release_recordings",
                        lambda _client, mbid: {"classification": "provider_unavailable"})
    down = run([track(1, "Glass Harbour", 1, seconds=420), track(2, "Paper Boats", 2)],
               {"one.flac": {"isrc": "GBAAA9400017", "musicbrainz_recording_id": ""}})
    assert down["results"][1]["reason"] == "provider_unavailable" and down["retry"] is True
    assert down["results"][2]["recording_mbid"] == "rec-1-2"
    monkeypatch.setattr(track_identity_worker, "lookup_release_recordings", lookup)
    # No track in doubt: no file is opened and nothing is asked.
    asked.clear()
    sure = run([track(1, "Glass Harbour", 1), track(2, "Paper Boats", 2)], {})
    assert asked == [] and sure["found"] == []


def test_a_started_server_tells_the_first_pass_s_progress_before_its_lane_has_a_turn():
    """Owner-visible: Library status says how far the songs are while artists and albums are still being read."""
    class Repository:
        reads = 0

        def backfill_progress(self):
            self.reads += 1
            return {"track_identity_backfill_in_progress": True, "track_identity_backfill_checked": 28,
                    "track_identity_backfill_total": 14000}

        def claim_work(self, *, now, asked_only):
            return None

        def claim_recording_releases(self, *, now):
            return None

    told, repository = [], Repository()
    processor = track_identity_worker.TrackIdentityProcessor(repository=repository, client=None, progress=told.append)
    for _pass in range(3):
        assert processor.process_asked() is None
    assert told == [{"track_identity_backfill_in_progress": True, "track_identity_backfill_checked": 28,
                     "track_identity_backfill_total": 14000}]
    assert repository.reads == 1, "read once for a start, not on every pass"



@pytest.mark.parametrize("failures, again", [(0, True), (5, False)])
def test_an_album_that_breaks_the_step_is_closed_and_not_asked_about_every_ten_minutes(failures, again):
    class Repository:
        failed = None

        def fold_marks(self, *, now):
            return 0

        def tell_title_languages(self):
            return False

        def claim_album(self, *, now):
            return {"album_id": 4, "library_id": 1, "request_number": 2, "failure_count": failures, "in_backfill": False}

        def load_album(self, album_id, *, now):
            raise ValueError("a release this cannot store")

        def fail_album(self, claim, *, retry, observed_at):
            self.failed = (claim["album_id"], retry)

    repository = Repository()
    with pytest.raises(ValueError):
        track_identity_worker.TrackIdentityProcessor(repository=repository, client=None).process_next(worker_id="t")
    assert repository.failed == (4, again)


def test_a_work_whose_answer_cannot_be_stored_rests_like_one_without_an_answer(monkeypatch):
    class Repository:
        rested = []

        def claim_work(self, *, now, asked_only):
            return "work-1"

        def store_work(self, **_kept):
            raise ValueError("an answer this cannot store")

        def rest(self, *, kind, mbid, observed_at):
            self.rested.append((kind, mbid))

    monkeypatch.setattr(track_identity_worker, "lookup_work", lambda _client, _mbid: {"classification": "complete"})
    processor = track_identity_worker.TrackIdentityProcessor(repository=Repository(), client=None)
    processor._told = True
    with pytest.raises(ValueError):
        processor.process_asked()
    assert Repository.rested == [("work", "work-1")]


def test_a_related_recording_keeps_its_year_and_whether_it_is_a_video():
    from music_app.services.musicbrainz_recordings_client import _Found

    one, video, plain = (f"0000000e-0000-4000-8000-00000000000{n}" for n in (1, 2, 3))
    found = _Found()
    found.add_recording({"id": one, "title": "Glass Harbour", "relations": [
        {"type": "music video", "target-type": "recording", "direction": "backward",
         "recording": {"id": video, "title": "Glass Harbour (video)", "first-release-date": "1998-05-02", "video": True}},
        {"type": "edit", "target-type": "recording", "direction": "backward",
         "recording": {"id": plain, "title": "Glass Harbour (edit)", "video": "no"}}]})

    kept = {row["related_mbid"]: (row["first_release_date"], row["video"]) for row in found.rows()["recording_relations"]}
    assert kept == {video: ("1998-05-02", True), plain: (None, None)}

