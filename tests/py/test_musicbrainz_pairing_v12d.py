"""Matcher 12, fourth feedback batch: suites, no-match rules and confident matches."""
from __future__ import annotations

from music_app.services.musicbrainz_evidence import album_signals


def _local(titles, seconds=200):
    return [{"title": title, "track_number": number, "duration_seconds": seconds}
            for number, title in enumerate(titles, 1)]


def test_titles_that_share_only_their_numbers_after_a_shared_head_never_agree():
    local = _local([f"Other song {n}" for n in range(1, 7)])
    remote = [{"title": title} for title in ("Night One", "Night Two", "Night Three", "Night Four", "Night Five",
                                             "Night Six")]
    assert "track_list" not in album_signals({"tracks": local}, {"tracks": remote})
    # The same heads with songs after the number still agree on the songs.
    local = _local([f"Harbour Suite {n}: {song}" for n, song in enumerate(("Tide", "Gulls", "Pier"), 1)])
    remote = [{"title": f"Harbour Suite, Part {n}: {song}"} for n, song in enumerate(("Tide", "Gulls", "Pier"), 1)]
    assert "track_list" in album_signals({"tracks": local}, {"tracks": remote})


SUITE_LOCAL = [("Prologue", 180), ("Cedar Suite I - Roots", 240), ("Cedar Suite II - Bark", 200),
               ("Cedar Suite III - Leaves", 260), ("Cedar Suite IV - Crown", 300), ("Epilogue", 210)]


def _release(tracks):
    return {"media": [{"position": 1, "tracks": [{"position": n, "title": title, "length": seconds * 1000}
                                                 for n, (title, seconds) in enumerate(tracks, 1)]}]}


def _files(tracks):
    return [{"title": title, "track_number": n, "disc_number": 1, "duration_seconds": seconds}
            for n, (title, seconds) in enumerate(tracks, 1)]


def test_a_suites_parts_pair_with_the_one_release_track_naming_it_when_their_lengths_add_up():
    from music_app.services.musicbrainz_track_order import pair_tracks
    release = _release([("Prologue", 180), ("Cedar Suite", 1001), ("Epilogue", 210)])
    paired = pair_tracks(_files(SUITE_LOCAL), release)
    assert [(entry["track_number"], entry["release_position"], entry["joined"]) for entry in paired["pairing"]] == [
        (1, 1, False), (2, 2, "merged"), (3, 2, "merged"), (4, 2, "merged"), (5, 2, "merged"), (6, 3, False)]
    assert {entry["length_delta_s"] for entry in paired["pairing"][1:5]} == {-1.0}
    assert paired["quality"] == "order_exact"
    signals = album_signals({"tracks": _files(SUITE_LOCAL)}, {"tracks": release["media"][0]["tracks"]})
    assert {"track_list", "track_count"} <= signals and "tracks_differ" not in signals


def test_one_file_holding_a_whole_suite_pairs_with_the_releases_parts_and_lengths_must_add_up():
    from music_app.services.musicbrainz_track_order import pair_tracks
    joined = [("Prologue", 180), ("Cedar Suite", 1001), ("Epilogue", 210)]
    paired = pair_tracks(_files(joined), _release(SUITE_LOCAL))
    assert [(entry["track_number"], entry["release_position"], entry["joined"]) for entry in paired["pairing"]] == [
        (1, 1, False), (2, 2, "split"), (3, 6, False)]
    # A suite part's sum far from the file's length is not that suite.
    paired = pair_tracks(_files([("Prologue", 180), ("Cedar Suite", 700), ("Epilogue", 210)]), _release(SUITE_LOCAL))
    assert all(entry["joined"] != "split" for entry in paired["pairing"])


def test_an_instrumental_album_and_the_regular_one_never_agree_by_title_either_way():
    from music_app.services.musicbrainz_evidence import title_agreement
    assert title_agreement("Lantern Gate - The Instrumentals", "Lantern Gate") is None
    assert title_agreement("Lantern Gate", "Lantern Gate (instrumental)") is None
    assert title_agreement("Lantern Gate (Instrumental)", "Lantern Gate - The Instrumentals") is not None
    assert title_agreement("Lantern Gate", "Lantern Gate (Deluxe)") is not None


def test_an_album_of_one_or_two_songs_is_decided_only_on_its_titles():
    from music_app.services.musicbrainz_release_identity import _decision
    group = {"id": "00000000-0000-4000-8000-0000000000f1", "title": "Lantern Gate"}

    def decided(titles, signals):
        album = {"id": 1, "title": "Lantern Gate", "tracks": [{"title": title, "duration_seconds": 200}
                                                             for title in titles]}
        return _decision(album, {"title": "exact", "group": group, "signals": set(signals), "level": "strong",
                                 "release_id": "00000000-0000-4000-8000-0000000000f2"})["state"]

    assert decided(["Glass Song"], {"durations", "year", "track_count"}) == "unresolved"
    assert decided(["Glass Song", "Other Song"], {"durations", "year", "track_count"}) == "unresolved"
    assert decided(["Glass Song", "Other Song"], {"track_list", "track_count", "year"}) == "release"
    assert decided(["A", "B", "C"], {"durations", "year", "track_count"}) == "release_group"
    # One song matches only on everything: its title, its length and the year (and, below, its artist).
    assert decided(["Glass Song"], {"track_list", "track_count", "year"}) == "unresolved"
    assert decided(["Glass Song"], {"track_list", "track_count", "durations"}) == "unresolved"
    assert decided(["Glass Song"], {"track_list", "track_count", "durations", "year"}) == "release"


def test_a_one_song_album_credited_to_another_artist_is_never_decided():
    from music_app.services.musicbrainz_release_identity import _one_song_credited_elsewhere
    one = {"id": 1, "title": "Lantern Gate", "tracks": [{"title": "Glass Song", "duration_seconds": 200}]}
    two = {**one, "tracks": one["tracks"] * 2}
    found = {"local_album_id": 1, "state": "release", "signals": ["artist_differs", "durations", "track_list", "year"]}
    assert _one_song_credited_elsewhere(one, found)
    assert not _one_song_credited_elsewhere(two, found)
    assert not _one_song_credited_elsewhere(one, {**found, "signals": ["durations", "track_list", "year"]})
    # The artist the song's folder names, credited with it, is the album's own (G-ROW-20).
    assert not _one_song_credited_elsewhere(one, {**found, "signals": [*found["signals"], "folder_artist"]})


def test_an_unresolved_album_that_is_another_local_albums_bonus_disc_is_decided_to_that_disc():
    from music_app.services.musicbrainz_release_identity import bonus_disc_decisions
    main_titles = ["Glass Stairwell", "Lower Ground", "Fire Exit"]
    bonus_titles = ["Night One", "Night Two", "Night Three"]
    group = "00000000-0000-4000-8000-0000000000a1"
    single, deluxe = "00000000-0000-4000-8000-0000000000a2", "00000000-0000-4000-8000-0000000000a3"

    def stored(mbid, *media):
        return {"release_mbid": mbid, "tracks": {f"{m}:{p}": [f"rec-{m}-{p}", title] for m, titles in
                                                  enumerate(media, 1) for p, title in enumerate(titles, 1)}}

    albums = [{"id": 1, "title": "Ten Floors", "tracks": _files([(title, 200) for title in main_titles])},
              {"id": 2, "title": "Night Sessions", "tracks": _files([(title, 200) for title in bonus_titles])},
              {"id": 3, "title": "Elsewhere", "tracks": _files([("Other", 200), ("Songs", 200)])}]
    results = [{"local_album_id": 1, "state": "release", "release_group_mbid": group, "release_mbid": single,
                "disc_position": None, "signals": ["track_count", "track_list"], "diagnostic": None},
               {"local_album_id": 2, "state": "unresolved", "diagnostic": "no_title_match", "signals": []},
               {"local_album_id": 3, "state": "unresolved", "diagnostic": "tracks_differ", "signals": []}]
    editions = {group: [stored(single, main_titles), stored(deluxe, main_titles, bonus_titles)]}
    assert bonus_disc_decisions(albums, results, editions) == {1: {
        "release_group_mbid": group, "release_mbid": deluxe, "disc_position": 2, "main_album_key": "1"}}
    from music_app.services.musicbrainz_release_identity import DIAGNOSTICS
    assert "bonus_disc_of_local_album" in DIAGNOSTICS, "stored with its decision, not dropped"
    # Without a main album decided to the group, nothing is asked.
    results[0] = {"local_album_id": 1, "state": "unresolved", "diagnostic": "tracks_differ", "signals": []}
    assert bonus_disc_decisions(albums, results, editions) == {}


def test_titles_agree_with_their_suite_part_dropped_on_either_side():
    from music_app.services.musicbrainz_track_order import pair_tracks
    songs = [("Harbour Lights", 240), ("Cedar Hall", 200), ("Amber Road", 260), ("Quiet Water", 300)]
    for local_titles in (["One: Harbour Lights", "Two: Cedar Hall", "Three: Amber Road", "Quiet Water"],
                         ["Vela Suite, Part 1 - Harbour Lights", "Vela Suite, Part 2 - Cedar Hall",
                          "Vela Suite, Part 3 - Amber Road", "Quiet Water"],
                         ["Vela Suite A) Harbour Lights", "Vela Suite B) Cedar Hall", "Vela Suite C) Amber Road",
                          "Quiet Water"]):
        local = _files([(title, seconds) for title, (_song, seconds) in zip(local_titles, songs)])
        release = _release(songs)
        signals = album_signals({"tracks": local}, {"tracks": release["media"][0]["tracks"]})
        assert {"track_list", "track_count", "durations"} <= signals, local_titles
        assert pair_tracks(local, release)["quality"] == "order_exact"
        # And the other way: the release names the suite, the files only the songs.
        reverse = _release([(title, seconds) for title, (_song, seconds) in zip(local_titles, songs)])
        assert "track_list" in album_signals({"tracks": _files(songs)}, {"tracks": reverse["media"][0]["tracks"]})


def test_a_greek_letter_agrees_with_its_name_in_any_script():
    from music_app.services.musicbrainz_evidence import title_agreement
    assert title_agreement("Пси", "Ψ") == "exact"
    assert title_agreement("Omega", "Ω") == "exact"
    assert title_agreement("Альфа и Омега", "Α и Ω") == "exact"
    assert title_agreement("Hi Fi", "Χ Φ") is None, "a Latin word keeps its own meaning"


def test_music_from_a_title_agrees_with_the_title():
    from music_app.services.musicbrainz_evidence import title_agreement
    assert title_agreement("Lantern Gate", "Music From Lantern Gate") == "exact"
    assert title_agreement("Music from Lantern Gate", "Lantern Gate") == "exact"
    assert title_agreement("Lantern", "Music From Lantern Gate") != "exact"


def test_near_titles_in_place_agree_with_lengths_within_three_percent():
    local = [("Glass Witness", 698), ("The Greatone's Dreams", 462), ("All This Time Togther", 431),
             ("Brught Back to Harbour", 231), ("The Messenger", 243), ("Source of the Rivers", 332),
             ("Raise Your Lanterns", 626)]
    remote = [("Glass Witnesses: a). Sea Song / b). Shore", 696), ("The Great One's Dream: a). Flood", 460),
              ("All This Time Together: a). Our World", 429), ("Brought Back to Harbour", 225),
              ("The Messenger", 239), ("Source of the River", 324), ("Raise Your Lanterns: a). Dawn", 616)]
    signals = album_signals({"tracks": _files(local)}, {"tracks": _release(remote)["media"][0]["tracks"]})
    assert "track_list" in signals and "tracks_differ" not in signals
    # Past 3 % a length still differs.
    far = [(title, seconds + 30) for title, seconds in remote]
    assert "track_list" not in album_signals({"tracks": _files(local)}, {"tracks": _release(far)["media"][0]["tracks"]})


def test_suite_parts_agree_by_their_songs_whatever_marks_the_part():
    local = [("Harbour Lights Part I", 71), ("Harbour Lights Part II", 207), ("Quiet Water", 452),
             ("Cedar Hall Part I - Roots", 264), ("Cedar Hall Part II - Bark", 200),
             ("Amber Road Part I - The Long Mile", 663), ("Amber Road Part II - Home", 506)]
    remote = [("Harbour Lights, Part I", 72), ("Harbour Lights, Part II", 207), ("Quiet Water", 479),
              ("Cedar Hall A) Roots", 263), ("Cedar Hall B) Bark", 201), ("Amber Road A) The Long Mile", 663),
              ("Amber Road B) Home", 507)]
    signals = album_signals({"tracks": _files(local)}, {"tracks": _release(remote)["media"][0]["tracks"]})
    assert {"track_list", "track_count"} <= signals


def test_most_of_an_edition_in_place_with_some_titles_renamed_is_that_edition_missing_its_last_tracks():
    remote = [("Opening", 102), ("Inner Pictures Part I", 374), ("Inner Pictures Part II", 379), ("Choice", 290),
              ("Devotion Part I", 404), ("Devotion Part II", 354), ("Blossoms", 309), ("Daily", 415),
              ("Boiling", 352), ("Bitter", 344), ("Rebirth", 494), ("Lost One", 295), ("Last One", 599)]
    local = [("Opening", 102), ("Colours", 374), ("Unlimited", 379), ("Choice", 289), ("After Hours", 402),
             ("Flying", 353), ("Blossoms", 309), ("Daily", 407), ("Boiling", 350), ("Bitter", 344), ("Rebirth", 490)]
    signals = album_signals({"tracks": _files(local)}, {"tracks": _release(remote)["media"][0]["tracks"]})
    assert {"incomplete", "track_list", "renamed_track"} <= signals
    # Out of place, or with most titles otherwise, it is not.
    shuffled = local[1:] + local[:1]
    assert "incomplete" not in album_signals({"tracks": _files(shuffled)},
                                             {"tracks": _release(remote)["media"][0]["tracks"]})
    renamed = [(f"Other {n}", seconds) for n, (_title, seconds) in enumerate(local)]
    assert "incomplete" not in album_signals({"tracks": _files(renamed)},
                                             {"tracks": _release(remote)["media"][0]["tracks"]})


def test_an_edition_with_mixes_after_the_album_is_found_with_every_file_a_few_seconds_shorter():
    songs = [("Perfect Pair", 254), ("Model", 231), ("Sleepless", 319), ("Open Heart", 186), ("Clouds", 287),
             ("Industry", 425), ("Dig", 197), ("Warning", 209), ("Tongues Part III", 363), ("Barber Shop", 98),
             ("Zone A", 105), ("Zone B", 273)]
    remote = songs + [("Sleepless (long mix)", 447), ("Sleepless (club mix)", 325), ("Sleepless (dance mix)", 378)]
    local = [(title, seconds - shorter) for (title, seconds), shorter in zip(songs, (4, 4, -1, 2, 3, 1, 1, 1, 3, 4, 5, 5))]
    signals = album_signals({"tracks": _files(local)}, {"tracks": _release(remote)["media"][0]["tracks"]})
    assert "incomplete" in signals and "renamed_track" not in signals


UNNAMED_SUITE = [("Opening", 302), ("Is It Over", 353), ("Free Passage", 158), ("Dusk", 257), ("Haze", 229),
                 ("Long Ago", 261), ("Reflections", 110), ("Chosen", 141), ("Mockery", 178), ("Unbroken", 215),
                 ("Steel World", 338), ("Defeat", 150), ("Doom", 338), ("Finale", 145), ("Haze Again", 166)]


def test_files_whose_lengths_add_up_to_the_one_release_track_left_where_they_are_are_that_track():
    from music_app.services.musicbrainz_evidence import joined_suites
    from music_app.services.musicbrainz_track_order import pair_tracks
    release = _release([("Opening", 300), ("Is It Over", 351), ("Free Passage", 156), ("Dusk", 255),
                        ("The Crown", 2278)])
    remote = release["media"][0]["tracks"]
    assert joined_suites(_files(UNNAMED_SUITE), remote) == ([(range(4, 15), 4)], [])
    signals = album_signals({"tracks": _files(UNNAMED_SUITE)}, {"tracks": remote})
    assert {"track_list", "track_count"} <= signals
    paired = pair_tracks(_files(UNNAMED_SUITE), release)
    assert [pair["joined"] for pair in paired["pairing"]] == [False] * 4 + ["merged"] * 11
    assert {pair["length_delta_s"] for pair in paired["pairing"][4:]} == {-7.0}
    # Lengths that do not add up, or nothing agreeing around the gap, join nothing.
    long = _release([("Opening", 300), ("Is It Over", 351), ("Free Passage", 156), ("Dusk", 255), ("The Crown", 2400)])
    assert joined_suites(_files(UNNAMED_SUITE), long["media"][0]["tracks"]) == ([], [])
    other = _release([("Other", 300), ("Songs", 2278)])
    assert joined_suites(_files(UNNAMED_SUITE[3:]), other["media"][0]["tracks"]) == ([], [])


def test_a_band_named_after_its_leader_agrees_written_with_a_possessive_or_with_and_the():
    from music_app.services.musicbrainz_evidence import name_keys
    assert name_keys("Orin Vale’s Glass Project") & name_keys("Orin Vale & The Glass Project")
    assert name_keys("Orin Vale's Glass Project") & name_keys("Orin Vale and the Glass Project")
    assert not name_keys("Orin Vale") & name_keys("Orin Vale & The Glass Project")


def test_titles_whose_numbers_are_swapped_agree_where_every_length_fits_in_place():
    local = [("Групповая импровизация №2", 952), ("Групповая импровизация №1", 2808)]
    remote = [("Групповая Импровизация # 1 • Group Improvisation # 1", 956),
              ("Групповая Импровизация # 2 • Group Improvisation # 2", 2800)]
    assert "track_list" in album_signals({"tracks": _files(local)}, {"tracks": _release(remote)["media"][0]["tracks"]})
    # A classical work's number, catalogue number or key always tells the works apart.
    for one, other in (("Serenade, Op. 22", "Serenade, Op. 44"), ("Sonata # 1", "Sonata # 2"),
                       ("Trio in D # 1", "Trio in D # 2"), ("Нocturne, BWV 12", "Нocturne, BWV 13")):
        assert "track_list" not in album_signals(
            {"tracks": _files([(one, 300), ("Other Piece Entirely", 200)])},
            {"tracks": _release([(other, 301), ("Other Piece Entirely", 200)])["media"][0]["tracks"]})
    # Lengths out of place leave the numbers to tell the songs apart.
    swapped = [(title, seconds) for (title, _), (_, seconds) in zip(remote, reversed(remote))]
    assert "track_list" not in album_signals({"tracks": _files(local)},
                                             {"tracks": _release(swapped)["media"][0]["tracks"]})


def test_a_classical_work_numbered_otherwise_in_place_refuses_the_release():
    from music_app.services.musicbrainz_musical_keys import works_differ
    assert works_differ("Symphony No. 40 in G minor", "Symphony No. 41 in G minor")
    assert works_differ("Divertimento in D, K. 136", "Divertimento in D, K. 251")
    assert works_differ("Concerto in D major", "Concerto in E flat major")
    assert not works_differ("Symphony No. 5 in C minor", "Symphony No. 5 in C minor, Op. 67")
    assert not works_differ("Song # 1", "Song # 2")
    signals = album_signals({"tracks": _files([("Serenade, Op. 22", 300), ("Other Piece Entirely", 200)])},
                            {"tracks": _release([("Serenade, Op. 44", 340), ("Other Piece Entirely", 200)])["media"][0]["tracks"]})
    assert "track_list" not in signals and "tracks_differ" in signals
    # One mistagged work among many, its length in place, is a tag to correct, not another programme.
    works = [(f"Dance No. {number} in D", 200 + number * 7) for number in range(1, 9)]
    mistagged = [("Dance No. 9 in D", 207), *works[1:]]
    assert "track_list" in album_signals({"tracks": _files(mistagged)},
                                         {"tracks": _release(works)["media"][0]["tracks"]})


def test_each_pairing_entry_names_its_local_track():
    from music_app.services.musicbrainz_track_order import pair_tracks
    files = [{**track, "id": 500 + index} for index, track in enumerate(_files([("First Song", 200), ("Second Song", 210)]))]
    release = _release([("First Song", 200), ("Second Song", 210), ("Third Song", 220)])
    paired = pair_tracks(files, release)
    assert [entry["local_track_id"] for entry in paired["pairing"]] == [500, 501]
    assert all("local_track_id" not in entry for entry in paired["missing"] if "disc_number" not in entry)


def test_a_stored_pairing_keeps_each_files_own_entry_with_its_join_and_track():
    from music_app.services.musicbrainz_release_identity_postgres import parse_track_pairing
    stored = [{"disc_number": 1, "track_number": 0, "release_disc": 1, "release_position": 5, "length_delta_s": -7.0,
               "joined": "merged", "local_track_id": 9105},
              {"disc_number": 1, "track_number": 0, "release_disc": 1, "release_position": 5, "length_delta_s": -7.0,
               "joined": "merged", "local_track_id": 9106}]
    parsed = parse_track_pairing({"release_mbid": "r", "match_quality": "order_exact", "track_pairing": stored})
    assert parsed["pairing"] == {(1, 0): (1, 5)}, "the place-keyed map stays as it was"
    assert [(entry["local_track_id"], entry["joined"]) for entry in parsed["entries"]] == [
        (9105, "merged"), (9106, "merged")]


def test_a_tag_cut_off_inside_a_year_in_brackets_is_that_version_not_a_part_number():
    from music_app.services.musicbrainz_track_order import same_track_title
    # 30 characters, an ID3v1 tag's length: "(2" is where "(2004 version)" was cut off.
    assert same_track_title("Lanterns Over The Quiet Bay (2", "Lanterns over the Quiet Bay (2004 version)")
    assert not same_track_title("Lanterns Over The Quiet Bay (2", "Lanterns over the Quiet Bay")
    # A title of another length keeps its part number, and a cut-off part stays that part.
    assert not same_track_title("Lanterns (2", "Lanterns (2004 version)")
    assert not same_track_title("Lanterns Over The Bay, Part I", "Lanterns Over The Bay, Part III")


def test_a_degree_sign_after_n_is_the_ordinal_numero():
    from music_app.services.musicbrainz_evidence import fold
    assert fold("N° 6") == fold("Nº 6") == fold("No 6")
    # A temperature keeps its degree sign out of the words.
    assert fold("Minus 40° North") == "minus 40 north"


def test_a_medley_written_without_spaces_round_its_slash_agrees_with_one_of_its_songs():
    from music_app.services.musicbrainz_track_order import same_track_title
    assert same_track_title("Harbour Lights", "Main Title/Harbour Lights")
    assert same_track_title("Harbour Lights", "Wren Story Soundtrack: Main Title/Harbour Lights",
                            frozenset({"wren story soundtrack"}))
    # A name with a slash in it is no medley, nor are numbers.
    assert not same_track_title("DC", "AC/DC")
    assert not same_track_title("7", "24/7")
