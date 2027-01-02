"""How well a Discogs release fits a local album (Delivery 4). Invented releases; nothing calls Discogs."""
from __future__ import annotations

from music_app.services.discogs_edition_scoring import (
    edition_comparison,
    edition_differences,
    joined_tracks,
    may_be_one_file,
    promising_versions,
    same_songs,
    score_release,
)
from music_app.services.discogs_metadata import DiscogsMetadataClient

SONGS = [("Harbour Lights", 200), ("Salt Road", 250), ("Low Tide", 300), ("Lantern Hill", 180)]


def album(songs=SONGS, **extra):
    return {"id": 7, "title": "Tidewater", "year": 1998, "local_name": "Vela Coast", "canonical_name": None,
            "tracks": [{"title": title, "duration_seconds": seconds, "disc_number": 1, "track_number": number}
                       for number, (title, seconds) in enumerate(songs, start=1)], **extra}


def payload(songs=SONGS, **extra):
    return {"title": "Tidewater", "year": 1998, "artists": [{"id": 42, "name": "Vela Coast"}], "identifiers": [],
            "tracklist": [{"position": str(number), "type_": "track", "title": title,
                           "duration": f"{seconds // 60}:{seconds % 60:02d}" if seconds else ""}
                          for number, (title, seconds) in enumerate(songs, start=1)], **extra}


def release(songs=SONGS, **extra):
    return DiscogsMetadataClient(lambda path, params: payload(songs, **extra)).release(600)["release"]


def score(local, remote, **options):
    return score_release(local, remote, agreement="exact", **options)


def reasons(scored):
    return {reason["key"]: reason["agrees"] for reason in scored["reasons"]}


def test_the_same_tracks_at_the_same_lengths_are_an_exact_fit_with_its_reasons():
    scored = score(album(), release())
    assert (scored["fit"], scored["disc_position"]) == ("exact", None)
    assert reasons(scored) == {"tracks": True, "lengths": True}
    assert "All 4 tracks agree" in [reason["text"] for reason in scored["reasons"]]


def test_unknown_lengths_are_certain_but_never_exact():
    scored = score(album(), release([(title, 0) for title, _seconds in SONGS]))
    assert scored["fit"] == "strong" and reasons(scored)["lengths"] is None
    assert scored["score"] < score(album(), release())["score"]


def test_an_edition_missing_a_song_is_partial_and_another_album_is_none():
    partial = score(album(), release(SONGS[:3]))
    assert partial["fit"] == "partial" and reasons(partial)["tracks"] is False
    assert score(album(), release([("Iron", 100), ("Copper", 90), ("Tin", 400), ("Zinc", 333)])) is None


def test_files_that_only_lack_tracks_of_an_edition_are_all_on_it():
    assert score(album(), release())["holds_all"] is True
    assert score(album(), release([(title, 0) for title, _seconds in SONGS]))["holds_all"] is True, "by titles alone"
    assert score(album(SONGS[:3]), release())["holds_all"] is True
    assert score(album(SONGS[:1]), release())["holds_all"] is True, "one song of it"
    assert score(album(), release(SONGS[:3]))["holds_all"] is False


def test_what_differs_from_an_edition_names_its_tracks_lengths_and_discs():
    theirs = [("Harbour Lights", 200), ("Salt Road", 250), ("Low Tide", 95), ("Iron", 120)]
    near, texts = edition_differences(album(), release(theirs))
    assert texts == ["1 of your 4 tracks is not on it: Lantern Hill", "It lists 1 track you do not have: Iron",
                     "Other lengths: Low Tide (yours 5:00, there 1:35)"]
    far, _texts = edition_differences(album(), release([("Iron", 100), ("Copper", 90)]))
    assert near > far
    two = [{"position": f"{disc}-1", "type_": "track", "title": title, "duration": "3:20"}
           for disc, title in ((1, "Harbour Lights"), (2, "Iron"))]
    assert "It has 2 discs, your album 1" in edition_differences(album(), release(tracklist=two))[1]
    many = [(f"Song {number}", 1000 + number * 9) for number in range(30)]
    assert edition_differences(album(many), release())[1][0].endswith("Song 4 and 25 more")


def _rows(local, remote):
    return [(row["change"], row["position"], row["title"], row["remote_position"], row["remote_title"])
            for row in edition_comparison(local, remote)["tracks"]]


def test_a_closest_edition_is_told_track_by_track():
    theirs = [("Harbour Lights", 200), ("Salt Road", 250), ("Low Tide", 95), ("Iron", 120)]
    compared = edition_comparison(album(), release(theirs))
    assert compared["differs"] == edition_differences(album(), release(theirs))[1]
    assert compared["album_differs"] == []
    assert compared["tracks"] == [
        {"position": "3", "title": "Low Tide", "seconds": 300, "remote_position": "3", "remote_title": "Low Tide",
         "remote_seconds": 95, "change": "length"},
        {"position": "4", "title": "Lantern Hill", "seconds": 180, "remote_position": "", "remote_title": "",
         "remote_seconds": 0, "change": "absent"},
        {"position": "", "title": "", "seconds": 0, "remote_position": "4", "remote_title": "Iron", "remote_seconds": 120,
         "change": "missing"}]
    assert _rows(album(), release()) == [], "what agrees has no row"
    assert _rows(album(), release([("Harbour Lights (Remastered)", 200), *SONGS[1:]])) == [
        ("title", "1", "Harbour Lights", "1", "Harbour Lights (Remastered)")]


def test_an_edition_in_another_order_tells_the_places_and_no_titles():
    turned = [SONGS[1], SONGS[0], SONGS[2], ("Lantern Hill (Remastered)", 180)]
    assert _rows(album(), release(turned)) == [("position", "1", "Harbour Lights", "2", "Harbour Lights"),
                                               ("position", "2", "Salt Road", "1", "Salt Road")]


def test_places_name_their_disc_where_either_side_has_several_and_a_release_unlike_the_files_is_told_in_words():
    two = [{"position": f"{disc}-{number}", "type_": "track", "title": title, "duration": f"{seconds // 60}:{seconds % 60:02d}"}
           for disc, number, title, seconds in ((1, 1, "Harbour Lights", 200), (1, 2, "Salt Road", 250), (1, 3, "Low Tide", 300),
                                                (1, 4, "Lantern Hill", 180), (2, 1, "Iron", 120))]
    compared = edition_comparison(album(), release(tracklist=two))
    assert compared["album_differs"] == ["It has 2 discs, your album 1"]
    many = [(f"Song {number}", 1000 + number * 9) for number in range(70)]
    compared = edition_comparison(album(many), release())
    assert compared["tracks"] == [] and compared["differs"]


def test_an_album_held_as_one_file_is_no_other_edition():
    whole = [("Tidewater", 930)]
    assert may_be_one_file(album(whole), release()) is True
    assert may_be_one_file(album(whole), release([(title, 0) for title, _seconds in SONGS])) is True, "no lengths"
    assert may_be_one_file(album([("Tidewater", 240)]), release()) is False
    assert may_be_one_file(album(), release()) is False


def test_editions_of_one_album_are_told_apart_by_barcode_country_format_and_year():
    local = album(known={"barcode": "0 12345 67890 5", "country": "GB", "year": "1998", "formats": ["CD"]})
    own = release(identifiers=[{"type": "Barcode", "value": "012345678905"}], country="UK",
                  formats=[{"name": "CD", "qty": "1"}])
    other = release(identifiers=[{"type": "Barcode", "value": "999999999993"}], country="Japan", year=2011,
                    formats=[{"name": "Vinyl", "qty": "1"}])
    assert reasons(score(local, own)) == {"tracks": True, "lengths": True, "barcode": True, "year": True,
                                          "country": True, "format": True}
    assert {key for key, agrees in reasons(score(local, other)).items() if agrees is False} == {
        "barcode", "year", "country", "format"}
    unknown = score(local, release(year=None))
    assert score(local, own)["score"] > unknown["score"] > score(local, other)["score"]


def test_the_year_in_the_tags_never_counts_and_the_musicbrainz_release_year_does():
    # The tags say 1998. Without a MusicBrainz release no edition gains or loses by its year.
    in_the_tags_year, later = release(year=1998), release(year=2011)
    assert score(album(), in_the_tags_year) == score(album(), later)
    assert "year" not in reasons(score(album(), in_the_tags_year))
    # With one its year decides alone, also when it is later than the tags' year.
    known = album(known={"year": "2011-05-02"})
    assert reasons(score(known, later))["year"] is True
    assert reasons(score(known, in_the_tags_year))["year"] is False
    assert score(known, later)["score"] > score(known, in_the_tags_year)["score"]
    assert promising_versions(album(), [{"id": 1, "year": "2011"}, {"id": 2, "year": "1998"}]) == [1, 2]
    assert promising_versions(known, [{"id": 1, "year": "1998"}, {"id": 2, "year": "2011"}]) == [2, 1]


def test_a_catalogue_number_and_label_in_the_folder_name_count_and_their_absence_does_not():
    labels = [{"id": 31, "name": "Quiet Label", "catno": "QL-001"}]
    named = score(album(names="Tidewater 1998 - Tidewater [Quiet Label QL001]"), release(labels=labels))
    assert reasons(named)["catno"] is True and reasons(named)["label"] is True
    assert {"catno", "label"}.isdisjoint(reasons(score(album(names="Tidewater"), release(labels=labels))))
    private = [{"id": 32, "name": "Vela Coast", "catno": "1998"}]
    folder = "Tidewater Vela Coast - 1998 - Tidewater"
    assert {"catno", "label"}.isdisjoint(reasons(score(album(names=folder), release(labels=private))))


SUITE = [{"position": "1", "type_": "track", "title": "Harbour Lights", "duration": "3:20"},
         {"position": "2", "type_": "index", "title": "Salt Road", "duration": "", "sub_tracks": [
             {"position": "2.1", "type_": "track", "title": "I. Dawn", "duration": "2:00"},
             {"position": "2.2", "type_": "track", "title": "II. Dusk", "duration": "2:10"}]},
         {"position": "3", "type_": "track", "title": "Low Tide", "duration": "5:00"},
         {"position": "4", "type_": "track", "title": "Lantern Hill", "duration": "3:00"}]


def test_a_suite_listed_part_by_part_is_the_one_file_the_library_holds():
    scored = score(album(), release(tracklist=SUITE))
    assert scored["fit"] == "exact" and reasons(scored)["joined"] is True


def test_a_suite_the_library_holds_as_separate_files_is_read_as_listed():
    parts = [SONGS[0], ("Salt Road - I - Dawn", 120), ("Salt Road - II - Dusk", 130), SONGS[2], SONGS[3]]
    scored = score(album(parts), release(tracklist=SUITE))
    assert scored["fit"] == "exact" and "joined" not in reasons(scored)


def test_lettered_parts_join_and_vinyl_sides_do_not():
    lettered = release([("One", 60), ("Two", 70), ("Three", 80)])["tracks"]
    for track, position in zip(lettered, ("1", "2a", "2b")):
        track["position"] = position
    joined = joined_tracks(lettered)
    assert [(track["title"], track["length"]) for track in joined] == [("One", 60000), ("Two / Three", 150000)]
    for track, position in zip(lettered, ("A1", "A2", "B")):
        track["position"] = position
    assert joined_tracks(lettered) is None


def test_an_album_that_is_one_disc_of_a_release_names_the_disc():
    both = [("Iron", 100), ("Copper", 90), ("Tin", 400)]
    tracklist = [{"position": f"{disc}-{number}", "type_": "track", "title": title,
                  "duration": f"{seconds // 60}:{seconds % 60:02d}"}
                 for disc, songs in ((1, both), (2, SONGS)) for number, (title, seconds) in enumerate(songs, start=1)]
    scored = score(album(), release(tracklist=tracklist))
    assert (scored["fit"], scored["disc_position"]) == ("exact", 2)


def test_a_translated_tracklist_counts_by_its_count_and_lengths():
    scored = score(album(), release([(f"Другая песня {number}", seconds)
                                     for number, (_title, seconds) in enumerate(SONGS)]))
    assert scored["fit"] == "strong" and "titles" in reasons(scored)


def test_versions_are_read_likeliest_first_and_video_ones_never():
    local = album(known={"country": "GB", "year": "1998", "formats": ["CD"]})
    versions = [{"id": 1, "format": "LP, Album", "major_formats": ["Vinyl"], "country": "Japan", "year": "2011"},
                {"id": 2, "format": "DVD-V", "major_formats": ["DVD"], "country": "UK", "year": "1998"},
                {"id": 3, "format": "CD, Album", "major_formats": ["CD"], "country": "UK", "year": "1998"},
                {"id": 4, "format": "CD, Album", "major_formats": ["CD"], "country": "UK", "year": "1998"}]
    assert promising_versions(local, versions) == [3, 4, 1]
    assert promising_versions(local, versions, main_release=4) == [4, 3, 1]


def _instrumental(songs):
    return [(f"{title} (Instrumental)", seconds) for title, seconds in songs]


def test_an_instrumental_album_is_never_the_songs_and_one_marker_may_have_been_left_out():
    assert score(album(_instrumental(SONGS)), release()) is None
    assert score(album(), release(_instrumental(SONGS))) is None
    one = [*SONGS[:3], *_instrumental(SONGS[3:])]
    for scored in (score(album(one), release()), score(album(), release(one)), score(album(one), release(one))):
        assert scored["fit"] == "exact"
    # The release holds the song too: its instrumental is another track.
    both = release([*SONGS, *_instrumental(SONGS[3:])])
    assert score(album(one), both)["reasons"][1]["text"] == "It lists 1 track you do not have"


def test_an_instrumental_album_is_one_by_its_title_or_by_every_track():
    named = {"title": "Tidewater (Instrumentals)"}
    assert score(album(**named), release()) is None, "a link alone does not make them one"
    assert score(album(), release(**named)) is None
    assert score(album(**named), release(**named))["fit"] == "exact"
    assert score(album(**named), release(_instrumental(SONGS)))["fit"] == "exact"
    assert score(album(_instrumental(SONGS)), release(**named))["fit"] == "exact"


def test_what_differs_says_that_an_instrumental_release_holds_other_recordings():
    _near, texts = edition_differences(album(_instrumental(SONGS)), release())
    assert texts == ["Its tracks are other recordings"]


def _named(songs, version):
    return [(f"{title} ({version})", seconds) for title, seconds in songs]


def test_a_whole_album_of_another_version_needs_the_lengths_of_its_songs():
    longer = [(title, seconds + 40) for title, seconds in SONGS]
    for version in ("Live", "Harbour Remix", "Demo", "Acoustic"):
        assert score(album(_named(longer, version)), release()) is None, version
        assert score(album(longer, title=f"Tidewater ({version})"), release()) is None, version
        # The same lengths are the same recordings, whichever side left the word out.
        assert score(album(_named(SONGS, version)), release())["fit"] == "exact", version
        assert score(album(title=f"Tidewater ({version})"), release(_named(SONGS, version)))["fit"] == "exact", version


def test_one_song_named_as_a_version_on_one_side_pairs_while_its_length_agrees():
    remote = [*SONGS[:3], *_named(SONGS[3:], "Live")]
    assert score(album(), release(remote))["fit"] == "exact"
    assert score(album(remote), release())["fit"] == "exact"
    longer = [*SONGS[:3], ("Lantern Hill (Live)", 200)]
    assert score(album(), release(longer))["fit"] == "partial", "20 s longer is another recording"


def test_a_release_that_names_another_part_is_not_the_album_and_one_that_names_none_only_with_its_songs_and_lengths():
    numbered, unknown = album(title="Tidewater, Vol. 2"), [(title, 0) for title, _seconds in SONGS]
    for remote in (release(title="Tidewater, Vol. 3"), release(unknown, title="Tidewater")):
        assert score(numbered, remote, linked=True) is None, remote["title"]
        _near, texts = edition_differences(numbered, remote)
        assert texts == ["Its title names another part"]
    # The matcher's own rule: the same songs at the same lengths are the numbered album.
    for title in ("Tidewater", "Tidewater Part II"):
        assert score(numbered, release(title=title))["fit"] == "exact", title


def test_a_songs_second_file_is_the_instrumental_the_release_lists_beside_it():
    remote = [*SONGS, *_instrumental(SONGS[:1])]
    assert score(album([*SONGS, SONGS[0]]), release(remote))["fit"] == "exact"


def on_media(songs=SONGS, media=("CD", "DVD"), **extra):
    """A release listing the same songs on each medium ("CD-1", "DVD-1"), with lengths on the first alone."""
    return release(songs, tracklist=[
        {"position": f"{medium}-{number}", "type_": "track", "title": title,
         "duration": f"{seconds // 60}:{seconds % 60:02d}" if medium == media[0] else ""}
        for medium in media for number, (title, seconds) in enumerate(songs, start=1)], **extra)


def test_positions_naming_their_medium_are_one_disc_for_each_medium():
    assert [track["disc"] for track in on_media()["tracks"]] == [1] * 4 + [2] * 4
    assert [track["disc"] for track in on_media(media=("CD1", "CD2", "DVD"))["tracks"]] == [1] * 4 + [2] * 4 + [3] * 4
    # A medium named beside plain numbers comes after their disc.
    mixed = release(tracklist=[{"position": position, "type_": "track", "title": position, "duration": ""}
                               for position in ("1", "2", "DVD-1", "DVD-2")])
    assert [track["disc"] for track in mixed["tracks"]] == [1, 1, 2, 2]
    # Numbered discs keep their numbers, and a vinyl side is no disc.
    numbered = release(tracklist=[{"position": position, "type_": "track", "title": position, "duration": ""}
                                  for position in ("2-1", "2-2", "A1", "B-1")])
    assert [track["disc"] for track in numbered["tracks"]] == [2, 2, 1, 1]


def test_files_of_the_cd_are_exactly_the_cd_of_a_release_that_adds_a_dvd():
    scored = score(album(), on_media())
    assert (scored["fit"], scored["disc_position"]) == ("exact", 1)


def test_lengths_follow_the_one_rule_for_paired_songs_3_s_or_3_percent_nearly_all_none_past_15_s():
    from music_app.services.musicbrainz_track_order import paired_lengths_agree

    # (seconds apart, the listed length): 12 s on a 400 s song is within 3 %; 5 s on a 100 s song is not.
    assert paired_lengths_agree([(12, 400), (-3, 100), (0, 200), (1, 200), (2, 200)]) == (5, True)
    assert paired_lengths_agree([(5, 100), (0, 200), (0, 200), (0, 200), (0, 200)]) == (4, True), "four of five is 80 %"
    assert paired_lengths_agree([(5, 100), (5, 100), (0, 200), (0, 200), (0, 200)]) == (3, False)
    assert paired_lengths_agree([(16, 600), *[(0, 200)] * 9]) == (10, False), "one past 15 s, however long the song"
    assert paired_lengths_agree([]) == (0, False)
    # The edition's mark and its exact fit use it: a long song a few seconds off (another transfer) still agrees.
    long_songs = [("Harbour Lights", 400), ("Salt Road", 450), ("Low Tide", 500), ("Lantern Hill", 380)]
    off = [("Harbour Lights", 408), *long_songs[1:]]
    scored = score(album(long_songs), release(off))
    assert scored["fit"] == "exact" and reasons(scored)["lengths"] is True
    assert "Track lengths agree" in [reason["text"] for reason in scored["reasons"]]


def test_karaoke_copies_of_the_albums_songs_are_not_counted_where_the_release_lists_none():
    two, copies = SONGS[:2], [("Harbour Lights (Instrumental)", 200), ("Salt Road (Karaoke)", 250)]
    untimed = release([(title, 0) for title, _seconds in two])
    scored = score(album(two + copies), untimed)
    assert (scored["fit"], scored["holds_all"], scored["unpaired"], scored["aside"]) == ("strong", True, [], 2)
    assert "2 karaoke or instrumental copies are not counted" in [reason["text"] for reason in scored["reasons"]]
    assert score(album(two + copies), release(two))["fit"] == "strong", "an edition with them is closer"
    whole = score(album(two + copies), release(two + copies))
    assert (whole["holds_all"], whole["aside"]) == (True, 0)
    assert score(album(two + SONGS[2:]), untimed) is None, "other songs count"


def test_the_albums_songs_under_another_title_are_told_by_titles_and_lengths_or_by_more_lengths_alone():
    five = [*SONGS, ("Night Ferry", 215)]
    abroad = [(f"\u0416\u0417\u0419 {letter}", seconds) for letter, (_title, seconds) in zip("\u0410\u0411\u0412\u0413\u0414", five)]
    assert same_songs(album(), release(title="Other")) == "album"
    assert same_songs(album(five), release(abroad, title="Other")) == "album", "titles in another language"
    assert same_songs(album(), release(abroad[:4], title="Other")) is None, "four lengths alone are too few"
    for script in (abroad, [(f"Sang {number}", seconds) for number, (_title, seconds) in enumerate(five)]):
        for apart, found in ((2, "album"), (3, None)):
            near = [*script[:4], (script[4][0], script[4][1] + apart)]
            assert same_songs(album(five), release(near, title="Other")) == found, "alone, every length is within 2 s"
    longer = release([(title, seconds - 11) for title, seconds in SONGS], title="Other")
    assert same_songs(album(), longer) == "album", "every file longer by a few seconds"
    assert same_songs(album(), release([(title, seconds - 11) for title, seconds in SONGS], title="Other (Live)")) is None
    apart = release([(title, seconds + 40 * (-1) ** place) for place, (title, seconds) in enumerate(SONGS)], title="Other")
    assert same_songs(album(), apart) == "songs", "another edition of it may agree"
    assert same_songs(album(), release(SONGS[:3], title="Other")) is None
    assert same_songs(album(), release([("Iron", 100), ("Copper", 90), ("Tin", 400), ("Zinc", 333)], title="Other")) is None
