"""Kinds of MusicBrainz data corrections, auto vs review, the guard and track pairing
(Delivery 2, S4)."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_correction_kinds import (
    AUTO_KINDS,
    classify,
    compare_album,
    completes_cut_off,
    is_drastic,
    names_another_artist,
    mark_foreign_folders,
    mark_other_albums_folders,
)


@pytest.mark.parametrize("field,current,proposed,kind", [
    ("title", "North End Of The Field", "North End of the Field", "case"),
    ("title", "Depart  From Harbour", "Depart From Harbour", "spacing"),
    ("title", "Depart From Harbour ", "Depart From Harbour", "spacing"),
    ("title", "Garden Of The Lanterns  (New Version)", "Garden of the Lanterns (new version)", "case_spacing"),
    ("title", "Variations IV. Repose", "Variations: IV. Repose", "punctuation"),
    ("title", "Rosa al Borde del Jardin", "Rosa al borde del jardín", "accents"),
    ("title", "Distant Harbou", "Distant Harbour", "small_edit"),
    ("title", "Example Divide (Feat. Fixture Guest-Singer)", "Example Divide", "edition_suffix"),
    ("title", "The Window", "Only at First Light", "track_title"),
    ("album", "Lanterns/Rivers", "Lanterns", "album_title"),
    ("artist", "FXB", "Fixture Example Band", "track_artist_renamed"),
    ("artist", "Sam Fixture", "Sam Fixture & Alex Example", "track_artist_joined"),
    ("album_artist", "The Paper Lamps", "The Lamps", "album_artist_renamed"),
    ("album_artist", "Sample Ensemble", "Robin Example & Sample Ensemble", "album_artist_joined"),
    ("artist", "The Paper Lamps", "Paper Lamps", "leading_the"),
    ("album_artist", "Paper Lamps", "The Paper Lamps", "leading_the"),
    ("artist", "the paper lamps", "Paper Lamps", "leading_the"),
    ("artist", "The Paper Lamps", "Paper Lamp", "track_artist_renamed"),
    ("artist", "Paper The Lamps", "Paper Lamps", "track_artist_renamed"),
    ("album_artist", "Unknown Artist", "Fixture Band", "placeholder"),
    ("artist", "", "Fixture Band", "placeholder"),
    ("album", "", "Amber Cedar", "placeholder"),
    ("title", "Track 01", "Sail Out", "placeholder"),
    ("title", "track 4", "Sail Out", "placeholder"),
    ("title", "Untitled", "Sail Out", "placeholder"),
    # The matcher's own placeholders (filename_evidence.is_placeholder): one definition for both.
    ("album_artist", "[unknown]", "Fixture Band", "placeholder"),
    ("artist", "[Unknown Artist]", "Fixture Band", "placeholder"),
    ("artist", "unknown", "Fixture Band", "placeholder"),
    ("album", "Unknown Album", "Amber Cedar", "placeholder"),
    ("title", "Audio Track 03", "Sail Out", "placeholder"),
    ("artist", "Unknown Pleasures Band", "Fixture Band", "track_artist_renamed"),
    ("title", "Track Of The Night", "Sail Out", "track_title"),
])
def test_each_kind(field, current, proposed, kind):
    assert classify(field, current, proposed) == kind


@pytest.mark.parametrize("current,proposed,valid", [
    ("1994", "1977", True),
    ("", "1977", True),  # a missing year filled from a confident match
    ("1977", "1977", False),
    ("1994", "77", False),
    ("1994", "1977-05-01", False),
    ("1994-05", "1977", False),
    ("199x", "1977", False),
    ("1994", "", False),
])
def test_an_original_year_is_a_four_digit_year_replacing_another_or_none(current, proposed, valid):
    from music_app.services.musicbrainz_correction_kinds import is_year_change

    assert is_year_change(current, proposed) is valid
    if valid:
        assert classify("year", current, proposed) == "original_year"


def test_trivial_kinds_apply_automatically_and_the_rest_wait_for_the_owner():
    assert AUTO_KINDS == {"case", "spacing", "case_spacing", "punctuation", "accents", "small_edit", "leading_the",
                          "placeholder", "sequence_title", "disc_split", "disc_track_number", "bonus_disc", "original_year",
                          "track_order", "suite_part"}


def _album(tracks, remote, **extra):
    return {"title": "Album", "artist_name": "Band", "release_title": "Album", "release_credit": "Band",
            "media": [{"position": 1, "tracks": [{"position": index, "title": title,
                                                  "artist_credit": [{"name": "Band"}]}
                                                 for index, title in enumerate(remote, start=1)]}],
            "tracks": [{"disc_number": 1, "track_number": index, "title": title, "artist": "Band"}
                       for index, title in enumerate(tracks, start=1)], **extra}


ORDER_EXACT = {"match_quality": "order_exact", "pairing": {}}


def _perfect(album, seconds=200):
    """Every track and its release track the same length: with agreeing titles, a perfect match."""
    for track in album["tracks"]:
        track["duration_seconds"] = seconds
    for medium in album["media"]:
        for track in medium["tracks"]:
            track["length"] = seconds * 1000
    return album


@pytest.mark.parametrize("local,remote", [
    ("Don't Wander", "Don’t Wander"),
    ('The "Paper" Ones', "The “Paper” Ones"),
    ("Track - One", "Track – One"),
    ("Sail Out", "Sail Out"),
])
def test_curly_punctuation_and_identical_text_are_not_differences(local, remote):
    assert compare_album(_album([local], [remote], pairing=ORDER_EXACT))["rows"] == []


def test_trivial_rows_apply_automatically_on_an_ordinary_album():
    result = compare_album(_album(["sail out", "New Shore", "Raise Your Lamp"],
                                  ["Sail Out", "New Shore", "Raise Your Lamp"], pairing=ORDER_EXACT))

    assert result["review_whole"] is False
    assert [(row["kind"], row["mode"]) for row in result["rows"]] == [("case", "auto")]


def test_a_half_changed_album_goes_to_review_whole_but_for_its_small_fixes():
    local = ["the painted ones", "The Window", "Lanterns Of The River", "Book Of Paper Boats", "Row Row Row"]
    remote = ["The Painted Ones", "Only at First Light", "Book of Paper Boats", "The Sailor", "Row Row Row"]

    result = compare_album(_album(local, remote, pairing=ORDER_EXACT))

    assert result["review_whole"] is True
    assert {(row["kind"], row["mode"]) for row in result["rows"]} >= {("case", "auto"), ("track_title", "review")}
    assert {row["mode"] for row in result["rows"] if row["kind"] != "case"} == {"review"}


def test_one_substantial_title_in_ten_stays_below_the_guard():
    local = [f"Song {number}" for number in range(1, 10)] + ["Old Name"]
    remote = [f"Song {number}" for number in range(1, 10)] + ["Completely Different"]

    result = compare_album(_album(local, remote, pairing=ORDER_EXACT))

    assert result["review_whole"] is False
    assert [(row["kind"], row["mode"]) for row in result["rows"]] == [("track_title", "review")]


def test_an_ambiguous_pairing_compares_no_tracks_and_goes_to_review_whole():
    result = compare_album(_album(["a"], ["A"], title="Older Name", pairing={"match_quality": "ambiguous", "pairing": {}}))

    assert result["review_whole"] is True
    assert [(row["field"], row["mode"]) for row in result["rows"]] == [("album", "review")]


def test_a_reordered_album_pairs_tracks_by_the_stored_pairing_not_by_position():
    pairing = {"match_quality": "reordered", "pairing": {(1, 1): (1, 2), (1, 2): (1, 1)}}

    result = compare_album(_album(["second song", "First Song"], ["First Song", "Second Song"], pairing=pairing))

    assert [(row["track_number"], row["current_value"], row["proposed_value"]) for row in result["rows"]] == [
        (1, "second song", "Second Song")]


def test_an_album_in_order_with_a_gap_pairs_tracks_by_the_stored_pairing_not_by_position():
    # Local tracks 1 and 2 are the release's 1 and 3: its track 2 has no file.
    pairing = {"match_quality": "order_exact", "pairing": {(1, 1): (1, 1), (1, 2): (1, 3)}}

    result = compare_album(_album(["First Song", "third song"], ["First Song", "Second Song", "Third Song"],
                                  pairing=pairing))

    assert [(row["track_number"], row["current_value"], row["proposed_value"]) for row in result["rows"]] == [
        (2, "third song", "Third Song")]


def test_without_a_stored_pairing_tracks_pair_by_position_only_where_titles_agree():
    result = compare_album(_album(["sail out", "The Window"], ["Sail Out", "Only at First Light"], pairing=None))

    assert [(row["track_number"], row["kind"]) for row in result["rows"]] == [(1, "case")]


# Classical albums: the composer comes first where MusicBrainz credits the composer first, with
# the same review rules as any album; no special composer handling.
COMPOSER_CREDIT = [{"name": "Tomáš Vzorník", "join_phrase": "; "}, {"name": "Pia Example"}]


def _classical(local_artist):
    return {"title": "Keyboard Pieces", "artist_name": local_artist, "release_title": "Keyboard Pieces",
            "release_credit": "Tomáš Vzorník; Pia Example", "pairing": ORDER_EXACT,
            "media": [{"position": 1, "tracks": [{"position": 1, "title": "Study",
                                                  "artist_credit": COMPOSER_CREDIT}]}],
            "tracks": [{"disc_number": 1, "track_number": 1, "title": "Study", "artist": local_artist}]}


@pytest.mark.parametrize("local_artist", ["Pia Example", "Pia Example; Tomáš Vzorník"])
def test_a_composer_first_credit_is_proposed_as_musicbrainz_orders_it_and_applies_on_a_perfect_match(local_artist):
    rows = compare_album(_perfect(_classical(local_artist)))["rows"]
    assert {(row["field"], row["proposed_value"], row["kind"], row["mode"]) for row in rows} == {
        ("album_artist", "Tomáš Vzorník; Pia Example", "album_artist_joined", "auto"),
        ("artist", "Tomáš Vzorník; Pia Example", "track_artist_joined", "auto"),
    }


def test_a_classical_album_already_credited_as_musicbrainz_does_has_no_correction():
    assert compare_album(_classical("Tomáš Vzorník; Pia Example"))["rows"] == []


def test_two_copies_of_one_song_at_one_position_are_one_change():
    album = _album(["sail out", "New Shore"], ["Sail Out", "New Shore"], pairing=ORDER_EXACT)
    album["tracks"].append(dict(album["tracks"][0]))

    rows = compare_album(album)["rows"]

    assert [(row["field"], row["track_number"], row["proposed_value"]) for row in rows] == [("title", 1, "Sail Out")]


def test_copies_of_a_song_do_not_weigh_twice_in_the_guard():
    album = _album(["The Window", "Song 2", "Song 3", "Song 4"],
                   ["Only at First Light", "Song 2", "Song 3", "Song 4"], pairing=ORDER_EXACT)
    album["tracks"].append(dict(album["tracks"][0]))

    assert compare_album(album)["review_whole"] is False, "one of four titles changes, not two of five"


def test_a_leading_the_never_replaces_a_credited_album_artist_name():
    # The credited name stays unless only punctuation or typography differs.
    from music_app.services.musicbrainz_correction_kinds import credited_album_artist

    credit = [{"name": "The Paper Lamps", "artist_name": "Paper Lamps", "join_phrase": ""}]
    assert credited_album_artist(credit) == "The Paper Lamps"


def test_matcher_kinds_apply_automatically_and_count_for_no_guard():
    # Every title changes, yet no placeholder fill counts as a substantial change.
    result = compare_album(_album(["Track 01", "Untitled"], ["Sail Out", "Raise Your Lamp"], pairing=ORDER_EXACT))
    assert [row["kind"] for row in result["rows"]] == ["placeholder", "placeholder"]
    assert result["review_whole"] is False
    assert {row["mode"] for row in result["rows"]} == {"auto"}


def test_edit_tags_pairs_tracks_exactly_as_data_correction_does():
    from music_app.services.musicbrainz_correction_kinds import paired_tracks

    local = [{"id": 1, "disc_number": 1, "track_number": 1, "title": "Second"},
             {"id": 2, "disc_number": 1, "track_number": 2, "title": "First"}]
    media = [{"position": 1, "tracks": [{"position": 1, "title": "First"}, {"position": 2, "title": "Second"}]}]

    def pairs(pairing, tracks=local):
        return [(track["id"], remote["title"])
                for _disc, _number, track, remote in paired_tracks({"tracks": tracks, "media": media, "pairing": pairing})]

    assert pairs({"match_quality": "order_exact"}) == [(1, "First"), (2, "Second")]
    assert pairs({"match_quality": "reordered", "pairing": {(1, 1): (1, 2), (1, 2): (1, 1)}}) == [
        (1, "Second"), (2, "First")]
    # An ambiguous pairing hints at nothing; without a stored one only agreeing titles pair.
    assert pairs({"match_quality": "ambiguous"}) == []
    assert pairs(None) == []
    assert pairs(None, [{**local[0], "title": "First"}]) == [(1, "First")]


# The matcher's proposals (0281), merged into the comparison. A sent kind names what the values
# alone can't show; it never makes a change automatic that the classifier sends for approval.
def _proposal(field, current, proposed, kind=None, disc=0, track=0):
    return {"field": field, "disc_number": disc, "track_number": track, "current_value": current,
            "proposed_value": proposed, "kind": kind}


def _rows(album):
    return [(row["field"], row["track_number"], row["proposed_value"], row["kind"], row["mode"])
            for row in compare_album(album)["rows"]]


def test_a_track_order_proposal_applies_automatically():
    # No edition has the album's own order (the matcher would have matched it), so the edition's order is shown at
    # once and listed in the Edits Queue, where Undo keeps the album's order. A track that moves to another disc
    # also has a disc number row at its place.
    from music_app.services.musicbrainz_correction_kinds import AUTO_KINDS

    swapped = {"match_quality": "reordered", "pairing": {(1, 1): (1, 2), (1, 2): (1, 1)}}
    album = _album(["Sail Out", "Low Tide"], ["Low Tide", "Sail Out"], pairing=swapped, proposals=[
        _proposal("track_number", "1", "2", "track_order", disc=1, track=1),
        _proposal("track_number", "2", "1", "track_order", disc=1, track=2),
        _proposal("disc_number", "1", "2", "track_order", disc=1, track=2),
        _proposal("title", "Sail Out", "Sail Out", "track_order", disc=1, track=1)])
    assert sorted(row for row in _rows(album) if row[3] == "track_order") == [
        ("disc_number", 2, "2", "track_order", "auto"),
        ("track_number", 1, "2", "track_order", "auto"),
        ("track_number", 2, "1", "track_order", "auto")], "never a tag field"
    assert "track_order" in AUTO_KINDS


def test_empty_disc_numbers_filled_in_are_their_own_change_and_no_track_order():
    fills = [_proposal("disc_number", "0", "2", "track_order", track=number) for number in (1, 2)]
    album = _album(["Sail Out", "Low Tide"], ["Sail Out", "Low Tide"], pairing=ORDER_EXACT, proposals=fills)
    assert _rows(album) == [("disc_number", 1, "2", "disc_split", "auto"), ("disc_number", 2, "2", "disc_split", "auto")]
    # Beside a song that moves it is part of that album's one order.
    album["proposals"] = [*fills, _proposal("track_number", "1", "2", "track_order", track=1)]
    assert {row[3] for row in _rows(album)} == {"track_order"}


@pytest.mark.parametrize("current,proposed,completes", [
    ("Lanterns for the Lower Harbour", "Lanterns for the Lower Harbour Bell and Other Night Songs", True),
    ("A Lantern for Marta - A Harbou", "A Lantern for Marta: A Harbour Evening and Other Songs", True),
    ("Lanterns for the…", "Lanterns for the Lower Harbour", True),
    ("Lantern", "Lantern Songs of the Lower Harbour", False),
    ("Lanterns for the Harbour Part 1", "Lanterns for the Harbour Part 12", False),
    ("Lanterns of the Harbour Part 1", "Lanterns of the Harbour Part 12", False),
    ("Lanterns for the Lower Harbour", "Lanterns for the Lower Harbour", False),
    ("Lanterns for the Lower Harbour", "Only at First Light, Lanterns for the Lower Harbour", False),
])
def test_a_name_that_completes_a_tag_cut_off_for_its_length_is_told_from_another_name(current, proposed, completes):
    assert completes_cut_off(current, proposed) is completes


def test_a_name_that_completes_a_cut_off_tag_shows_while_it_waits_on_an_uncertain_match():
    cut, whole = "A Lantern for Marta - A Harbou", "A Lantern for Marta: A Harbour Evening and Other Songs"
    for release_title, shown in ((whole, True), ("Only at First Light", False)):
        album = {**_album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT), "title": cut, "release_title": release_title,
                 "certain_match": False}
        [row] = [row for row in compare_album(album)["rows"] if row["field"] == "album"]
        assert (row["mode"], bool(row.get("pair_proven"))) == ("review", shown), "it is written only once approved"


def test_a_track_order_of_an_album_sent_to_review_whole_waits():
    # The title guard sends the whole album to review: its order waits with it.
    album = _album(["Sail Out", "One", "Two", "Three"], ["Low Tide", "Uno", "Dos", "Tres"], pairing=ORDER_EXACT,
                   proposals=[_proposal("track_number", "1", "2", "track_order", disc=1, track=1)])
    assert [row[4] for row in _rows(album) if row[3] == "track_order"] == ["review"]



def test_a_track_order_move_of_a_local_extra_keeps_its_extra_mark_and_every_other_row_has_none():
    # The album's own tracks the edition lacks are shown as extras in the proposed order.
    album = _album(["Sail Out", "Low Tide"], ["Low Tide", "Sail Out"], pairing=ORDER_EXACT, proposals=[
        _proposal("track_number", "1", "2", "track_order", disc=1, track=1),
        {**_proposal("track_number", "3", "4", "track_order", disc=1, track=3), "extra": True}])
    marks = {(row["field"], row["track_number"], row["kind"]): row["extra"] for row in compare_album(album)["rows"]}
    assert marks[("track_number", 3, "track_order")] is True
    assert set(marks.values()) == {True, False} and list(marks.values()).count(True) == 1

def test_an_original_year_proposal_applies_automatically_on_a_perfect_match():
    album = _perfect(_album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT,
                            proposals=[_proposal("year", "", "1977", "original_year")]))
    assert _rows(album) == [("year", 0, "1977", "original_year", "auto")]


@pytest.mark.parametrize("proposal", [
    _proposal("year", "1994", "77", "original_year"),
    _proposal("year", "1994", "1977", None),
    _proposal("year", "1994", "1977", "sequence_title"),
    _proposal("disc_number", "1", "2", None, disc=1, track=1),
    _proposal("track_number", "1", "2", "original_year", disc=1, track=1),
])
def test_a_proposal_whose_kind_does_not_fit_its_field_is_left_out(proposal):
    assert _rows(_album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT, proposals=[proposal])) == []


def test_a_matcher_kind_names_a_confident_change():
    album = _album(["Track 01", "Song 2"], ["Track 01", "Song 2"], pairing=ORDER_EXACT, proposals=[
        _proposal("title", "Track 01", "Sail Out", "sequence_title", disc=1, track=1),
        _proposal("disc_number", "1", "2", "disc_split", disc=1, track=2)])
    assert _rows(album) == [("title", 1, "Sail Out", "sequence_title", "auto"),
                            ("disc_number", 2, "2", "disc_split", "auto")]


@pytest.mark.parametrize("field,current,proposed,own", [
    ("title", "The Window", "Only at First Light", "track_title"),
    ("artist", "Sam Fixture", "Alex Example", "track_artist_renamed"),
    ("title", "Distant Harbour (Live)", "Distant Harbour", "edition_suffix"),
])
def test_a_sent_kind_never_makes_a_big_change_automatic(field, current, proposed, own):
    album = _album(["Song 1", "Song 2", "Song 3", "Song 4"], ["Song 1", "Song 2", "Song 3", "Song 4"],
                   pairing=ORDER_EXACT, proposals=[_proposal(field, current, proposed, "sequence_title", disc=1, track=1)])
    assert _rows(album) == [(field, 1, proposed, own, "review")]


def test_a_proposal_replaces_the_compared_change_at_its_place():
    album = _album(["track 1"], ["Track One"], pairing=ORDER_EXACT,
                   proposals=[_proposal("title", "track 1", "Opening", "sequence_title", disc=1, track=1)])
    assert _rows(album) == [("title", 1, "Opening", "sequence_title", "auto")]


def test_a_tag_exception_covers_a_proposal_too():
    album = _album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT, exceptions={("year", 0, 0, "1994", "1977"): "confirmed_edit"},
                   proposals=[_proposal("year", "1994", "1977", "original_year")])
    assert _rows(album) == []


def test_an_ambiguous_album_s_original_year_waits_as_a_year_not_as_a_whole_album_review():
    # The album is not certainly its release, so its year waits with its other album fields; the year depends on
    # the release group alone, so by itself it never lists the album as needing a whole review.
    album = _album(["Sail Out"], ["Sail Out"], pairing={"match_quality": "ambiguous"},
                   proposals=[_proposal("year", "1994", "1977", "original_year")])
    result = compare_album(album)
    assert _rows(album) == [("year", 0, "1977", "original_year", "review")]
    assert result["review_whole"] is False


def test_an_ambiguous_album_without_differences_waits_for_nothing():
    result = compare_album(_album(["a"], ["a"], pairing={"match_quality": "ambiguous", "pairing": {}}))
    assert result == {"rows": [], "review_whole": False}


def test_an_original_year_later_than_the_tag_is_never_proposed():
    # A compilation or two-in-one release group starts later than the album it collects.
    album = _album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT,
                   proposals=[_proposal("year", "1957", "2008", "original_year")])
    assert _rows(album) == []


@pytest.mark.parametrize("tag,released", [("[01]", "[dialogue]"), ("01", "[конферанс]"), ("1", "[Dialog]")])
def test_a_song_titled_with_its_number_shows_a_spoken_bit_and_its_file_keeps_the_number(tag, released):
    album = _album([tag, "Sail Out", "Low Tide", "Quay Dusk"], [released, "Sail Out", "Low Tide", "Quay Dusk"],
                   pairing=ORDER_EXACT)
    [row] = compare_album(album)["rows"]
    assert (row["field"], row["track_number"], row["current_value"], row["proposed_value"]) == ("title", 1, tag, "[dialogue]")
    assert (row["kind"], row["mode"], row["shown_only"]) == ("placeholder", "auto", True)


def test_spoken_bits_show_at_once_on_an_album_whose_other_titles_wait():
    album = _album(["[01]", "Sail Out", "[03]", "Quay Dusk"], ["[dialogue]", "Harbour Lantern", "[dialogue]", "Quay Dusk"],
                   pairing=ORDER_EXACT)
    modes = {row[1:3]: row[4] for row in _rows(album)}
    assert modes == {(1, "[dialogue]"): "auto", (2, "Harbour Lantern"): "review", (3, "[dialogue]"): "auto"}


def test_a_spoken_bit_is_found_by_the_stored_pairing_not_by_its_place():
    # The album lacks the release's third song: its "[03]" is the release's fourth, and what stands third is a song.
    album = _album(["Sail Out", "Low Tide", "[03]", "Quay Dusk"],
                   ["Sail Out", "Low Tide", "Harbour Lantern", "[dialogue]", "Quay Dusk"],
                   pairing={"match_quality": "partial", "pairing": {
                       (1, 1): (1, 1), (1, 2): (1, 2), (1, 3): (1, 4), (1, 4): (1, 5)}})
    assert [row[1:3] + row[4:] for row in _rows(album) if row[0] == "title"] == [(3, "[dialogue]", "auto")]


def test_spoken_bits_numbered_by_their_rank_show_too():
    # On the first disc by their rank, on the second by their rank over the release and by their own place.
    album = _album(["Sail Out", "[01]", "Low Tide", "02"], ["Sail Out", "[dialogue]", "Low Tide", "[конферанс]"], pairing=ORDER_EXACT)
    second = ["[03]", "Quay Dusk", "[3]", "[02]", "[06]"]
    album["tracks"] += [{"disc_number": 2, "track_number": index, "title": title, "artist": "Band"}
                        for index, title in enumerate(second, start=1)]
    album["media"].append({"position": 2, "tracks": [
        {"position": index, "title": title, "artist_credit": [{"name": "Band"}]}
        for index, title in enumerate(["[dialogue]", "Quay Dusk", "[dialogue]", "[dialogue]", "[dialogue]"], start=1)]})
    shown = [(row["disc_number"], row["track_number"], row["current_value"]) for row in compare_album(album)["rows"]
             if row["proposed_value"] == "[dialogue]"]
    # The second disc's fourth is its third spoken bit and the release's fifth: "[02]" is neither.
    assert shown == [(1, 2, "[01]"), (1, 4, "02"), (2, 1, "[03]"), (2, 3, "[3]"), (2, 5, "[06]")]


def _half_spoken(songs, released, **extra):
    """Every other song a spoken bit, numbered by its rank."""
    tags, titles = [], []
    for rank, (song, title) in enumerate(zip(songs, released), start=1):
        tags += [f"[{rank:02d}]", song]
        titles += ["[dialogue]", title]
    return _album(tags, titles, pairing=ORDER_EXACT, certain_match=True, group_known=True,
                  proposals=[_proposal("year", "2006", "1998", "original_year")], **extra)


def test_spoken_bits_never_send_an_album_to_review_whole():
    album = _half_spoken(["Sail Out", "Low Tide", "Quay Dusk", "Harbour lantern"],
                         ["Sail Out", "Low Tide", "Quay Dusk", "Harbour Lantern"])
    album["title"], album["release_title"] = "Bell Rope", "Bell Rope Sessions"
    result = compare_album(album)
    assert result["review_whole"] is False
    assert {(row["field"], row["track_number"], row["mode"]) for row in result["rows"]} == {
        ("title", 1, "auto"), ("title", 3, "auto"), ("title", 5, "auto"), ("title", 7, "auto"), ("title", 8, "auto"),
        ("album", 0, "auto"), ("year", 0, "auto")}


def test_spoken_bits_do_not_hide_songs_with_other_titles_from_the_guard():
    # Two songs of four have another title: half of the songs, whatever number of spoken bits stands between them.
    result = compare_album(_half_spoken(["Sail Out", "Low Tide", "Quay Dusk", "Bell Rope"],
                                        ["Sail Out", "Harbour Lantern", "Winter Ledger", "Bell Rope"]))
    assert result["review_whole"] is True
    assert {row["track_number"]: row["mode"] for row in result["rows"] if row["field"] == "title"} == {
        1: "auto", 3: "auto", 4: "review", 5: "auto", 6: "review", 7: "auto"}


@pytest.mark.parametrize("tag,released", [
    ("Talk", "[dialogue]"), ("07", "[dialogue]"), ("Track 01", "[dialogue]"), ("[01]", "[silence]"), ("[01]", "[untitled]")])
def test_no_other_title_becomes_a_spoken_bit(tag, released):
    album = _album([tag, "Sail Out"], [released, "Sail Out"], pairing=ORDER_EXACT)
    assert [row for row in _rows(album) if row[0] == "title"] == []


@pytest.mark.parametrize("special", ["[untitled]", "[silence]", "[unknown]", "[data track]", "[no title]"])
def test_a_musicbrainz_special_purpose_value_is_never_proposed(special):
    # MusicBrainz writes "[untitled]" or "[silence]" where a track has no real title: not a value.
    album = _album(["Untitled", "Track 11"], [special, special], pairing=ORDER_EXACT,
                   release_title=special, release_credit=special,
                   proposals=[_proposal("title", "Untitled", special, "sequence_title", disc=1, track=1)])
    album["media"][0]["tracks"][0]["artist_credit"] = [{"name": special}]
    assert _rows(album) == []


def test_a_bracketed_part_of_a_real_title_is_still_compared():
    album = _album(["Sail Out [Live]"], ["Sail Out [live]"], pairing=ORDER_EXACT)
    assert _rows(album) == [("title", 1, "Sail Out [live]", "case", "auto")]


@pytest.mark.parametrize("field,current,proposed", [
    ("album", "Лесная дорога", "Lesnaya doroga"),
    ("album_artist", "Пример", "Primer"),
    ("title", "Тихая река", "Tikhaya reka"),
    ("artist", "Пример", "Primer"),
    ("album", "Δρόμος", "Dromos"),
])
def test_a_non_latin_value_is_never_replaced_by_a_latin_one(field, current, proposed):
    # A transliterated pseudo-release or a foreign edition is not a correction of the original script.
    album = _album([current if field in ("title", "artist") else "Sail Out"],
                   [proposed if field == "title" else (current if field == "artist" else "Sail Out")],
                   pairing=ORDER_EXACT)
    if field == "album":
        album.update(title=current, release_title=proposed)
    elif field == "album_artist":
        album.update(artist_name=current, release_credit=proposed)
    elif field == "artist":
        album["tracks"][0]["artist"] = current
        album["media"][0]["tracks"][0]["artist_credit"] = [{"name": proposed}]
    assert _rows(album) == []
    assert _rows({**album, "proposals": [_proposal(field, current, proposed, "sequence_title", disc=1, track=1)]}) == []


@pytest.mark.parametrize("current,proposed,kind", [
    ("лесная дорога", "Лесная дорога", "case"),
    ("Example feat Пример", "Пример & Example", "album_artist_joined"),
])
def test_a_change_that_keeps_the_original_script_is_still_compared(current, proposed, kind):
    album = _album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT,
                   **({"title": current, "release_title": proposed} if kind == "case"
                      else {"artist_name": current, "release_credit": proposed}))
    assert [row[3] for row in _rows(album)] == [kind]


@pytest.mark.parametrize("field,current,proposed,proposable", [
    ("year", "1994", "1977", True),
    ("year", "", "1977", True),
    ("year", "1969", "1983", False),
    ("year", "1976", "1977", False),
    ("title", "Untitled", "[untitled]", False),
    ("title", "Тихая река", "Tikhaya reka", False),
    ("title", "Tikhaya reka", "Тихая река", True),
    # A bilingual title holding the tag's own Latin text: the tag is already its Latin half.
    ("album", "Under Fire", "アンダー・ファイア = Under Fire (Original Motion Picture Sound Track)", False),
    ("album", "under fire!", "アンダー・ファイア = Under Fire", False),
    ("album", "Under Fire", "Under Fire (Original Motion Picture Soundtrack)", True),
    ("album", "Unknown Album", "未知のアルバム = Unknown Album", True),
    ("album", "", "アンダー・ファイア = Under Fire", True),
])
def test_what_may_replace_a_tag(field, current, proposed, proposable):
    from music_app.services.musicbrainz_correction_kinds import is_proposable

    assert is_proposable(field, current, proposed) is proposable


@pytest.mark.parametrize("kept", ["approved", "removed_correction"])
def test_a_change_the_owner_approved_or_kept_stays_under_the_new_rules(kept):
    change = ("title", 1, 1, "Untitled", "[untitled]")
    year = ("year", 0, 0, "1969", "1983")
    album = _album(["Untitled"], ["[untitled]"], pairing=ORDER_EXACT,
                   proposals=[_proposal("year", "1969", "1983", "original_year")],
                   **({"approved": {change, year}} if kept == "approved"
                      else {"exceptions": {change: "removed_correction", year: "removed_correction"}}))
    assert {row[:3] for row in _rows(album)} == {("title", 1, "[untitled]"), ("year", 0, "1983")}


@pytest.mark.parametrize("pairing", [None, ORDER_EXACT])
def test_a_local_position_held_by_two_different_tracks_is_not_compared(pairing):
    # A second disc tagged without its disc number repeats disc 1's track numbers. A row addresses a track by
    # (disc, track), so neither track at a shared position can take another track's title.
    album = _album(["Opening", "Second"], ["Opening", "Second Song"], pairing=pairing)
    album["media"].append({"position": 2, "tracks": [{"position": 1, "title": "Score One", "artist_credit": [{"name": "Band"}]}]})
    album["tracks"].append({"disc_number": 1, "track_number": 1, "title": "Score One", "artist": "Band"})
    assert [(row[0], row[1], row[2]) for row in _rows(album)] == (
        [("title", 2, "Second Song")] if pairing else [])


@pytest.mark.parametrize("second_length", [200, 260])  # every length agrees, or one differs
def test_a_release_credited_to_another_artist_waits_for_approval_whole_however_well_it_fits(second_length):
    album = _perfect(_album(["Sail Out", "Harbour Song"], ["Sail Out", "Harbour Song"], pairing=ORDER_EXACT,
                            artist_name="Fixture Covers", release_credit="Robin Example"))
    album["tracks"][1]["duration_seconds"] = second_length
    for track in album["media"][0]["tracks"]:
        track["artist_credit"] = [{"name": "Robin Example"}]
    album["tracks"] = [{**track, "artist": "Fixture Covers"} for track in album["tracks"]]
    proposals = [_proposal("album_artist", "Fixture Covers", "Robin Example", "sequence_title")]
    for rows in (_rows(album), _rows({**album, "proposals": proposals})):
        assert sorted(rows) == [("album_artist", 0, "Robin Example", "album_artist_renamed", "review"),
                                ("artist", 1, "Robin Example", "track_artist_renamed", "review"),
                                ("artist", 2, "Robin Example", "track_artist_renamed", "review")]


@pytest.mark.parametrize(("current", "proposed", "mode"), [
    ("Fixture Covers", "Robin Example", "review"),  # someone else
    ("Ada North", "Ben North", "review"),  # one word in common is no shared name
    ("!!!", "???", "review"),
    ("Robin Exampel", "Robin Example", "auto"),  # a spelling
    ("robin example", "Robin Example", "auto"),
    ("Robin Example", "Röbin Example", "auto"),
    ("Example, Robin", "Robin Example", "auto"),
    ("Robin Example Band", "Robin Example", "auto"),  # one name holds the other
    ("Robin Example", "Robin Example Trio", "auto"),
    ("Robin Example 2.0", "Robin Example", "auto"),
    ("Example", "Robin Example", "auto"),
    ("Robin", "Robbin", "auto"),  # one letter
    ("Erik", "Eric", "auto"),
    ("Robin Example", "Robin Example & Casey Sample", "auto"),
    ("Casey Sample & Robin Example", "Robin Example & Casey Sample", "auto"),
    ("Unknown Artist", "Robin Example", "auto"),  # a placeholder names no one
])
def test_on_a_certain_match_only_another_artists_name_waits_for_approval(current, proposed, mode):
    album = _perfect(_album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT, artist_name=current, release_credit=proposed))
    assert [row[4] for row in _rows(album) if row[0] == "album_artist"] == [mode]
    assert names_another_artist(current, proposed) is (mode == "review") or current == "Unknown Artist"
    # Whoever saved the release by hand already chose its artist.
    assert [row[4] for row in _rows({**album, "artist_chosen": True}) if row[0] == "album_artist"] == ["auto"]


@pytest.mark.parametrize(("matched", "mode"), [("a1", "auto"), ("b2", "review"), (None, "review")])
def test_another_name_of_the_artist_the_album_is_matched_to_needs_no_approval(matched, mode):
    album = _perfect(_album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT, artist_name="Fixture Covers",
                            release_credit="Robin Example"))
    album.update(artist_mbid=matched, release_credit_parts=[
        {"name": "Robin Example", "artist_name": "Robin Example", "artist_mbid": "a1"}])
    assert [row[4] for row in _rows(album) if row[0] == "album_artist"] == [mode]


@pytest.mark.parametrize("various", [
    [{"name": "Various Artists", "artist_name": "Various Artists",
      "artist_mbid": "89ad4ac3-39f7-470e-963a-56509c546377"}],
    [{"name": "Various Artists"}],
])
def test_a_various_artists_release_gives_each_track_its_own_credit_and_never_various_artists(various):
    """A "Various Artists" credit names no one. Each track takes its own MusicBrainz credit;
    a track credited only to Various Artists keeps its tag."""
    album = _album(["Sail Out", "Harbour Song", "Last Light"], ["Sail Out", "Harbour Song", "Last Light"],
                   pairing=ORDER_EXACT, artist_name="Fixture Live Night", release_credit="Various Artists")
    credits = [[{"name": "Robin Example", "join_phrase": " & "}, {"name": "Casey Sample"}],
               [{"name": "Robin Example"}], various]
    for track, credit in zip(album["media"][0]["tracks"], credits):
        track["artist_credit"] = credit
    album["tracks"] = [{**track, "artist": "Fixture Live Night"} for track in album["tracks"]]

    track_rows = [row for row in _rows(album) if row[0] == "artist"]
    # Another name, not a joined credit: the local name is none of the credited artists.
    assert track_rows == [("artist", 1, "Robin Example & Casey Sample", "track_artist_renamed", "review"),
                          ("artist", 2, "Robin Example", "track_artist_renamed", "review")]


@pytest.mark.parametrize("pairing", [ORDER_EXACT, {"match_quality": "reordered", "pairing": {(1, 1): (1, 1), (1, 2): (1, 2), (1, 3): (1, 3)}}])
def test_a_few_placeholder_titles_take_the_paired_release_titles_automatically(pairing):
    # Paired by the matcher (lengths, sequence), "Track 2" and "Untitled" show the release's names at once;
    # each is an applied row the library owner can undo in Edits Queue. Files change only through Bulk Correction.
    album = _album(["Sail Out", "Track 2", "Untitled"], ["Sail Out", "Harbour Song", "Last Light"], pairing=pairing)
    result = compare_album(album)
    assert _rows(album) == [("title", 2, "Harbour Song", "placeholder", "auto"),
                            ("title", 3, "Last Light", "placeholder", "auto")]
    assert result["review_whole"] is False


def test_placeholder_titles_without_a_stored_pairing_take_nothing():
    # Unpaired, a placeholder can't be told apart from another song: nothing is proposed by position alone.
    assert _rows(_album(["Sail Out", "Track 2"], ["Sail Out", "Harbour Song"])) == []


def _beside_a_tagged_disc(pairing):
    # Disc 1 is tagged; the second disc's tracks carry no disc tag (none, or 0) and repeat its track numbers.
    album = _album(["Opening", "Second"], ["Opening", "Second"], pairing=pairing)
    album["media"].append({"position": 2, "tracks": [{"position": index, "title": title, "artist_credit": [{"name": "Band"}]}
                                                     for index, title in enumerate(["Score One", "Score Two"], start=1)]})
    album["tracks"] += [{"disc_number": None, "track_number": 1, "title": "score one", "artist": "Band"},
                        {"disc_number": 0, "track_number": 2, "title": "Score Two", "artist": "Band"}]
    return album


def _placed(album):
    return sorted((row["field"], row["disc_number"], row["track_number"], row["proposed_value"], row["kind"])
                  for row in compare_album(album)["rows"])


@pytest.mark.parametrize("pairing", [
    ORDER_EXACT,
    {"match_quality": "reordered", "pairing": {(1, 1): (1, 1), (1, 2): (1, 2), (0, 1): (2, 1), (0, 2): (2, 2)}},
])
def test_untagged_tracks_beside_a_tagged_disc_are_disc_0_and_pair_with_the_next_medium(pairing):
    # They take that medium's number too.
    assert _placed(_beside_a_tagged_disc(pairing)) == [
        ("disc_number", 0, 1, "2", "disc_split"), ("disc_number", 0, 2, "2", "disc_split"), ("title", 0, 1, "Score One", "case")]


def test_untagged_tracks_of_an_album_without_disc_tags_stay_disc_1():
    album = _album(["sail out", "Harbour Song"], ["Sail Out", "Harbour Song"], pairing=ORDER_EXACT)
    for track in album["tracks"]:
        track["disc_number"] = None
    assert _placed(album) == [("title", 1, 1, "Sail Out", "case")]


def test_a_disc_split_proposal_for_an_untagged_track_is_placed_at_disc_0():
    album = _beside_a_tagged_disc(ORDER_EXACT)
    album["proposals"] = [_proposal("disc_number", "", "2", "disc_split", disc=0, track=number) for number in (1, 2)]
    assert [row for row in _placed(album) if row[0] == "disc_number"] == [
        ("disc_number", 0, 1, "2", "disc_split"), ("disc_number", 0, 2, "2", "disc_split")]


@pytest.mark.parametrize(("credit", "shown"), [
    # MusicBrainz credits a leader beside the band named after them: the leader is said once.
    ([{"name": "Robin Example", "join_phrase": " и "}, {"name": "Robin Example и Fixture Orchestra"}],
     "Robin Example и Fixture Orchestra"),
    ([{"name": "Robin Example", "join_phrase": " & "}, {"name": "Robin Example & Friends", "join_phrase": " feat. "},
      {"name": "Casey Sample"}], "Robin Example & Friends feat. Casey Sample"),
    # Every name a credit joins is kept, as credited, with its join phrases.
    ([{"name": "Robin Example", "join_phrase": " & "}, {"name": "Casey Sample", "join_phrase": "’s "},
      {"name": "Fixture Ensemble"}], "Robin Example & Casey Sample’s Fixture Ensemble"),
    ([{"name": "Robin", "join_phrase": ""}, {"name": "Robinson"}], "RobinRobinson"),
])
def test_a_credit_never_builds_a_doubled_name(credit, shown):
    from music_app.services.musicbrainz_release_identity import credit_text

    assert credit_text(credit) == shown


@pytest.mark.parametrize(("local", "proposed"), [("Fixture Live Night", True), ("", True)])
def test_various_artists_is_proposed_for_the_album_artist_tag_even_over_one(local, proposed):
    """A Various Artists release's album artist is proposed for review, over a
    set tag too; its tracks keep their own artists."""
    album = _album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT, artist_name=local, release_credit="Various Artists")
    album["tracks"] = [{**track, "artist": "Band"} for track in album["tracks"]]

    assert [row[:3] for row in _rows(album) if row[0] == "album_artist"] == (
        [("album_artist", 0, "Various Artists")] if proposed else [])


@pytest.mark.parametrize(("credit", "shown"), [
    ([{"name": "Fixture Ensemble", "artist_name": "Fixture Ensemble"}], None),
    ([{"name": "Robin's Fixture Ensemble", "artist_name": "Fixture Ensemble"}], "Robin's Fixture Ensemble"),
    # The release's own credit, joined as credited, is what the album shows.
    ([{"name": "Robin Example", "artist_name": "Robin Example", "join_phrase": " & "},
      {"name": "Casey Sample", "artist_name": "Casey Sample", "join_phrase": "’s "},
      {"name": "Fixture Ensemble", "artist_name": "Fixture Ensemble"}], "Robin Example & Casey Sample’s Fixture Ensemble"),
    ([{"name": "Robin Example", "artist_name": "Robin Example", "join_phrase": " и "},
      {"name": "Robin Example и Fixture Orchestra", "artist_name": "Robin Example и Fixture Orchestra"}],
     "Robin Example и Fixture Orchestra"),
])
def test_an_album_shows_its_releases_own_credit(credit, shown):
    from music_app.services.musicbrainz_correction_display import credited_artist_name

    assert credited_artist_name(credit) == shown


@pytest.mark.parametrize(("local", "credit", "proposed"), [
    # The local artist under another credited form is shown, never written.
    ("Fixture Ensemble", [{"name": "Robin Example's Fixture Ensemble", "artist_name": "Fixture Ensemble"}], None),
    ("Fixture Ensemble", [{"name": "Robin Example & Casey Sample’s Fixture Ensemble", "artist_name": "Fixture Ensemble"}],
     None),
    ("Robin Example & Fixture Ensemble",
     [{"name": "Robin Example's Fixture Ensemble", "artist_name": "Fixture Ensemble"}], None),
    # The artist's own name never gives way to an abbreviated credit of it.
    ("Long Band Name", [{"name": "LBN", "artist_name": "Long Band Name"}], None),
    # A credit that adds artists to the local one waits for the library owner as a tag change.
    ("Fixture Ensemble", [{"name": "Robin Example", "artist_name": "Robin Example", "join_phrase": "; "},
                          {"name": "Fixture Ensemble", "artist_name": "Fixture Ensemble"}],
     "Robin Example; Fixture Ensemble"),
    # Another artist's release is still proposed.
    ("Fixture Ensemble", [{"name": "Casey's Band", "artist_name": "Casey Sample Band"}], "Casey's Band"),
])
def test_a_release_crediting_the_artist_under_another_form_shows_it_without_a_tag_change(local, credit, proposed):
    from music_app.services.musicbrainz_correction_kinds import credited_album_artist

    album = _album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT, artist_name=local,
                   release_credit=credited_album_artist(credit), release_credit_parts=credit)
    album["tracks"] = [{**track, "artist": "Band"} for track in album["tracks"]]

    rows = [row[2] for row in _rows(album) if row[0] == "album_artist"]
    assert rows == ([proposed] if proposed else [])


@pytest.mark.parametrize("credit", ["Фикстура & Струнные Киева", "Fixture Band & The Fixture Strings"])
def test_a_release_credit_that_adds_an_artist_applies_with_undo_on_a_perfect_match(credit):
    """A credit that adds an artist to the local one is the release's own credit: on a perfect match it applies,
    and Undo keeps the tag."""
    local = credit.split(" & ")[0]
    album = _perfect(_album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT, artist_name=local, release_credit=credit,
                            release_credit_parts=[{"name": part, "artist_name": part} for part in credit.split(" & ")]))
    album["tracks"] = [{**track, "artist": local} for track in album["tracks"]]
    album["media"][0]["tracks"][0]["artist_credit"] = [{"name": local, "join_phrase": " & "},
                                                      {"name": credit.split(" & ")[1]}]

    artist_rows = [row for row in _rows(album) if row[0] in ("album_artist", "artist")]

    assert [(field, proposed, mode) for field, _track, proposed, _kind, mode in artist_rows] == [
        ("album_artist", credit, "auto"), ("artist", credit, "auto")]


@pytest.mark.parametrize("field,current,proposed,kind", [
    # Joined: one side's artists are all on the other side, which adds or drops some.
    ("album_artist", "Steve Example", "Steve Example with The Sample Orchestra", "album_artist_joined"),
    ("album_artist", "Nick Example and the Sample Seeds", "Nick Example & the Sample Seeds", "album_artist_joined"),
    ("artist", "Robin Example & Casey Sample", "Robin Example", "track_artist_joined"),
    # Renamed: a collaboration given another name is not a joined credit, though one side has a join word.
    ("album_artist", "Wierfix & Vogample", "Quaterna Exemplum", "album_artist_renamed"),
    ("album_artist", "Mychael & Jeff Example", "Jeff & Mychael Example", "album_artist_renamed"),
    ("artist", "Fixture Live Night", "Robin Example & Casey Sample", "track_artist_renamed"),
])
def test_joined_only_where_one_credit_holds_every_artist_of_the_other(field, current, proposed, kind):
    assert classify(field, current, proposed) == kind


@pytest.mark.parametrize("current,proposed", [
    ("Mychael & Jeff Example", "Jeff & Mychael Example"),
    ("Steve Example", "Steve Example with The Sample Orchestra"),
    ("Nick Example and the Sample Seeds", "Nick Example & the Sample Seeds"),
    ("Distant Harbou", "Distant Harbour"),
    ("Sample Ensembel", "Sampel Ensemble"),
    ("Пример", "Primer"),
    ("Kino", "Кино"),
    ("Dimitris Exampleakis", "Exampleakis, Dimitris"),
])
def test_a_proposal_sharing_a_name_word_or_close_spelling_is_similar(current, proposed):
    assert not is_drastic(current, proposed)


@pytest.mark.parametrize("current,proposed", [
    ("Wierfix & Vogample", "Quaterna Exemplum"),
    ("The Window", "Only at First Light"),
    ("The Paper Lamps", "The Sample Orchestra"),
    ("Sam & Alex", "Kim and Lee"),
])
def test_a_proposal_sharing_nothing_with_the_tag_is_drastic(current, proposed):
    # Articles and join words are not shared names.
    assert is_drastic(current, proposed)


def test_a_track_credited_under_an_abbreviation_of_its_own_artist_keeps_its_tag():
    """The own name, not the less intrusive credited form, stays on every track."""
    credit = [{"name": "LBN", "artist_name": "Long Band Name"}]
    album = _album(["Sail Out", "Harbour Song"], ["Sail Out", "Harbour Song"], pairing=ORDER_EXACT,
                   artist_name="Long Band Name", release_credit="LBN", release_credit_parts=credit)
    album["tracks"] = [{**track, "artist": "Long Band Name"} for track in album["tracks"]]
    for track in album["media"][0]["tracks"]:
        track["artist_credit"] = credit

    assert [row for row in _rows(album) if row[0] in ("album_artist", "artist")] == []


DECIDED = "00000000-0000-4000-8000-0000000000d0"


def _release(index, title="Album", credit=(("Band", ""),), tracks=None):
    """One entry of 0408's integration.musicbrainz_release_group_editions.releases."""
    return {"release_mbid": DECIDED if index == 0 else f"00000000-0000-4000-8000-{index:012d}", "title": title,
            "artist_credit": [{"name": name, "artist_mbid": None, "join_phrase": join} for name, join in credit],
            "tracks": tracks or {}}


def _wrapped(local, remote, group=None, **extra):
    """``group``: the song's title on each other release of the group (None: that release lacks it)."""
    album = _album([local, "Sail Out"], [remote, "Sail Out"], pairing=ORDER_EXACT, release_mbid=DECIDED, **extra)
    if group is not None:
        recording = "00000000-0000-4000-8000-0000000000a1"
        album["group_releases"] = [_release(0, tracks={"1:1": [recording, remote]})] + [
            _release(index, tracks={} if title is None else {"1:4": [recording, title]})
            for index, title in enumerate(group, start=1)]
    return [(row[2], row[3]) for row in _rows(album) if row[0] == "title"]


@pytest.mark.parametrize("local,remote", [("Игра", "«Игра»"), ("Intro", "“Intro”"), ("Sail", "‹Sail›"),
                                          ("«Экспресс»", "Экспресс"), ("(Intro)", "Intro")])
def test_a_title_only_wrapped_or_unwrapped_is_proposed_where_every_release_of_the_group_has_it(local, remote):
    """A wrapper on some releases only is no proposal; on every release it is. Another
    release's track is found by its recording, wherever it sits."""
    assert _wrapped(local, remote, group=[remote]) == [(remote, "punctuation")]
    assert _wrapped(local, remote, group=[local]) == []
    assert _wrapped(local, remote) == [], "the group not known yet: no proposal"
    assert _wrapped(local, remote, group=[remote, None]) == [(remote, "punctuation")], "a release lacking the song"


def test_another_release_without_the_recording_is_read_at_the_same_place():
    album = _album(["Игра"], ["«Игра»"], pairing=ORDER_EXACT, release_mbid=DECIDED)
    album["group_releases"] = [_release(0, tracks={"1:1": [None, "«Игра»"]}), _release(1, tracks={"1:1": [None, "Игра"]})]
    assert [row[2] for row in _rows(album) if row[0] == "title"] == []
    album["group_releases"][1]["tracks"]["1:1"][1] = "«Игра»"
    assert [row[2] for row in _rows(album) if row[0] == "title"] == ["«Игра»"]


def test_another_change_beside_a_wrapper_is_still_proposed():
    assert _wrapped("Don-T Wander", "«Don't Wander»", group=["«Don't Wander»", "Don't Wander"]) == [
        ("«Don't Wander»", "punctuation")]


def test_an_approved_wrapper_change_stays_proposed():
    album = _album(["Игра"], ["«Игра»"], pairing=ORDER_EXACT,
                   approved={("title", 1, 1, "Игра", "«Игра»")})
    assert [row[2] for row in _rows(album)] == ["«Игра»"]


def _group_titles(*titles):
    return [_release(index, title=title) for index, title in enumerate(titles)]


def _group_credits(*credits):
    return [_release(index, credit=parts) for index, parts in enumerate(credits)]


def test_a_title_another_release_of_the_group_carries_is_never_changed():
    """A reissue's own title (an a.k.a.) stays; MusicBrainz's group title is not proposed."""
    album = _album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT, title="1313", release_title="Fixture Zero")
    assert [row[2] for row in _rows({**album, "group_releases": _group_titles("Fixture Zero", "1313 ")}) if row[0] == "album"] == []
    assert [row[2] for row in _rows({**album, "group_releases": _group_titles("Fixture Zero")}) if row[0] == "album"] == ["Fixture Zero"]
    assert [row[2] for row in _rows(album) if row[0] == "album"] == ["Fixture Zero"]


def test_an_album_artist_another_release_of_the_group_credits_is_never_changed():
    album = _album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT, artist_name="Fixture Old Name",
                   release_credit="Fixture New Name")
    album["tracks"] = [{**track, "artist": "Band"} for track in album["tracks"]]
    rows = lambda credits: [row[2] for row in _rows({**album, "group_releases": credits}) if row[0] == "album_artist"]
    assert rows(_group_credits([("Fixture New Name", "")], [("fixture old name", "")])) == []
    assert rows(_group_credits([("Fixture New Name", "")])) == ["Fixture New Name"]
    album["artist_name"] = "Fixture Old & Fixture Other"
    assert rows(_group_credits([("Fixture New Name", "")], [("Fixture Old", " & "), ("Fixture Other", "")])) == [], (
        "a credit of several artists reads as its names and join phrases")


def _titled(local, release):
    album = _album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT, title=local, release_title=release)
    return [row[2] for row in _rows(album) if row[0] == "album"]


def test_an_album_title_is_proposed_as_the_release_has_it_series_words_or_not():
    """The series shows beside the album; the title is MusicBrainz's."""
    assert _titled("A Rock Opera Episode 1: A Lamp Into Dreams' World", "Episode I: A Lamp Into Dreams' World") == [
        "Episode I: A Lamp Into Dreams' World"]
    assert _titled("A Rock Opera Episode 3: Harbor Lght", "Episode III: Harbor Light") == ["Episode III: Harbor Light"]


def _grouped(local, release, group, *, modes=True):
    album = _perfect(_album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT, title=local, release_title=release,
                            release_group_title=group))
    return [(row[2], row[4]) if modes else row[2] for row in _rows(album) if row[0] == "album"]


def test_an_album_found_by_its_songs_under_a_title_in_other_letters_is_proposed_that_title_and_it_waits():
    """The tag is in another script and the release, certain by its songs, is titled in Latin letters: the rename is
    proposed and never written by itself. Without that certainty nothing is proposed."""
    assert _grouped("Вёсла и Якоря", "Tin Lantern Ledger", "Tin Lantern Ledger") == [
        ("Tin Lantern Ledger", "review")]
    assert _grouped("Tin Lantern Ledger", "Tin Lantern Ledger", "Tin Lantern Ledger") == []

    unsure = _perfect(_album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT, title="Вёсла и Якоря",
                             release_title="Tin Lantern Ledger", release_group_title="Tin Lantern Ledger",
                             certain_match=False))
    assert [row for row in _rows(unsure) if row[0] == "album"] == []

    # A song's title in other letters is still not proposed.
    songs = _perfect(_album(["Тихая река"], ["Quiet River"], pairing=ORDER_EXACT, certain_match=True))
    assert [row for row in _rows(songs) if row[0] == "title"] == []


def test_a_release_title_that_puts_a_series_heading_before_its_groups_title_is_compared_as_the_groups_title():
    """The release only puts a series heading before its group's title: an album tagged with that title, or a near
    spelling of it, compares with the group's title, and never takes the heading."""
    release = "Lantern Collection, XV: Quiet Harbour"
    assert _grouped("Quiet Harbor", release, "Quiet Harbour") == [("Quiet Harbour", "auto")]
    assert _grouped("Quiet Harbour", release, "Quiet Harbour") == []
    assert _grouped("quiet harbour", "Lantern Collection - Quiet Harbour", "Quiet Harbour") == [("Quiet Harbour", "auto")]


def test_a_tag_with_the_heading_or_far_from_the_groups_title_compares_with_the_release_title_as_before():
    # The tag carries the heading: the release's title, as before.
    assert _grouped("Lantern Collection XV: Quiet Harbour", "Lantern Collection, XV: Quiet Harbour",
                    "Quiet Harbour", modes=False) == _titled("Lantern Collection XV: Quiet Harbour",
                                                             "Lantern Collection, XV: Quiet Harbour")
    # The tag is the part before the colon, not the group's title: the release's title, as before.
    assert _grouped("Fifty Gates", "Fifty Gates: Hill Songs", "Hill Songs", modes=False) == \
        _titled("Fifty Gates", "Fifty Gates: Hill Songs") == ["Fifty Gates: Hill Songs"]
    # A release title that is its group's title, or another one, is compared as before.
    assert _grouped("Quiet Harbor", "Quiet Harbour", "Quiet Harbour") == [("Quiet Harbour", "auto")]
    assert _grouped("Quiet Harbor", "Quiet Harbour (Deluxe)", "Quiet Harbour", modes=False) == \
        _titled("Quiet Harbor", "Quiet Harbour (Deluxe)")


@pytest.mark.parametrize("group", ["\u03a8", "\u25bc"])
def test_a_symbol_as_the_groups_title_against_a_spelled_out_tag_proposes_nothing(group):
    assert _grouped("Downward", f"Lantern Collection, XV: {group}", group) == []


@pytest.mark.parametrize("local,release", [("Volume 2", "Volume II"), ("Part IV", "Part 4"), ("Suite No. 3", "Suite No. III")])
def test_a_roman_or_arabic_numeral_is_no_title_change(local, release):
    assert _titled(local, release) == []


def _featured(local_title, remote_title, credit, local_artist="Fixture Jukebox"):
    album = _album([local_title], [remote_title], pairing=ORDER_EXACT, artist_name="Fixture Jukebox",
                   release_credit="Fixture Jukebox")
    album["tracks"][0]["artist"] = local_artist
    album["media"][0]["tracks"][0]["artist_credit"] = credit
    return {(row[0], row[2]) for row in _rows(album)}


JUKEBOX_FEAT = [{"name": "Fixture Jukebox", "artist_name": "Fixture Jukebox", "join_phrase": " feat. "},
                {"name": "Aubrey Example", "artist_name": "Aubrey Example"}]


def test_a_title_dropping_feat_is_proposed_with_the_credit_that_names_the_featured_artist():
    """The featured artist moves from the title to the track's credit, never lost."""
    assert _featured("Ice Sample (feat. Aubrey Example)", "Ice Sample", JUKEBOX_FEAT) == {
        ("title", "Ice Sample"), ("artist", "Fixture Jukebox feat. Aubrey Example")}
    assert _featured("Ice Sample ft. Aubrey Example", "Ice Sample", JUKEBOX_FEAT,
                     local_artist="Fixture Jukebox feat. Aubrey Example") == {("title", "Ice Sample")}


def test_a_title_keeps_feat_when_the_track_credit_does_not_name_the_featured_artist():
    credit = [{"name": "Fixture Jukebox", "artist_name": "Fixture Jukebox"}]
    assert _featured("Ice Sample (feat. Aubrey Example)", "Ice Sample", credit) == set()
    # Another change to the title is still proposed, keeping its "(feat. …)".
    assert _featured("Ice Sampel (feat. Aubrey Example)", "Ice Sample", credit) == {
        ("title", "Ice Sample (feat. Aubrey Example)")}


def _versioned(local, remote, seconds, length_ms):
    album = _album([local], [remote], pairing=ORDER_EXACT)
    album["tracks"][0]["duration_seconds"] = seconds
    if length_ms is not None:
        album["media"][0]["tracks"][0]["length"] = length_ms
    return [(row[2], row[3]) for row in _rows(album) if row[0] == "title"]


def test_a_version_word_is_added_only_to_a_track_whose_length_agrees():
    """The version words "(instrumental)", "(demo)", "(live)" are added where the release has them and the
    track is that version: paired by title, its length agreeing."""
    assert _versioned("Sail Out", "Sail Out (instrumental)", 241, 242_000) == [("Sail Out (instrumental)", "edition_suffix")]
    assert _versioned("Sail Out", "Sail Out (demo)", 241, 300_000) == []
    assert _versioned("Sail Out", "Sail Out (live)", 241, None) == []


def _marked(tag, listed, *, lengths=(200, 200_000), others=4, **album):
    """How the first song's title change is stored, beside ``others`` songs that agree."""
    names = [f"Harbour {name}" for name in ("North", "South", "East", "West")][:others]
    built = _album([tag, *names], [listed, *names], pairing=ORDER_EXACT)
    for index, track in enumerate(built["tracks"]):
        track["duration_seconds"] = lengths[0] if index == 0 else 200
    for index, track in enumerate(built["media"][0]["tracks"]):
        track["length"] = lengths[1] if index == 0 else 200_000
    return [row[2:] for row in _rows({"certain_match": True, **built, **album}) if row[:2] == ("title", 1)]


@pytest.mark.parametrize("marker", ["live", "demo", "Rowan Vale remix", "acoustic", "instrumental"])
def test_a_version_marker_musicbrainz_adds_applies_on_a_certain_match(marker):
    assert _marked("Sail Out", f"Sail Out ({marker})") == [(f"Sail Out ({marker})", "edition_suffix", "auto")]


def test_a_marker_applies_with_a_change_that_applies_by_itself_and_waits_with_any_other():
    assert _marked("sail out", "Sail Out (live)") == [("Sail Out (live)", "edition_suffix", "auto")]
    assert _marked("Sial Out", "Sail Out (live)") == [("Sail Out (live)", "edition_suffix", "auto")]
    assert [row[2] for row in _marked("Leaving", "Sail Out (live)")] == ["review"]
    assert [row[2] for row in _marked("Sail Out", "Sail Out (feat. Rowan Vale) (live)")] == ["review"]


@pytest.mark.parametrize(("listed", "options"), [
    ("Sail Out (live)", {"certain_match": False}),
    ("Sail Out (live)", {"source": "discogs"}),
    ("Sail Out (radio edit)", {}), ("Sail Out (2011 remaster)", {}),
    ("Sail Out (live)", {"exceptions": {("title", 1, 1, "Sail Out", "Sail Out (live)"): "removed_correction"}})])
def test_an_added_marker_waits_on_an_uncertain_match_from_discogs_after_undo_and_for_any_other_word(listed, options):
    assert [row[2] for row in _marked("Sail Out", listed, **options)] == ["review"]


@pytest.mark.parametrize(("marker", "other_length", "mode"), [
    ("instrumental", 200_000, "review"), ("instrumental", 290_000, "review"), ("instrumental", None, "review"),
    ("2013 remix", 201_000, "review"), ("demo", None, "review"), ("live", 290_000, "auto")])
def test_a_marker_waits_where_another_disc_of_the_release_holds_the_song_without_it(marker, other_length, mode):
    # An instrumental take is as long as the vocal one, so its marker waits whatever the other's length.
    names = [f"Harbour {name}" for name in ("North", "South", "East", "West")]
    built = _album(["Sail Out", *names], [f"Sail Out ({marker})", *names], pairing=ORDER_EXACT)
    for track in built["tracks"]:
        track["duration_seconds"] = 200
    for track in built["media"][0]["tracks"]:
        track["length"] = 200_000
    built["media"].append({"position": 2, "tracks": [{"position": 1, "title": "Sail Out", "length": other_length}]})
    assert [row[2:] for row in _rows({"certain_match": True, **built}) if row[:2] == ("title", 1)] == [
        (f"Sail Out ({marker})", "edition_suffix", mode)]


def test_a_marker_never_brings_another_part_number_with_it():
    assert [row[2] for row in _marked("Quiet Harbour", "Quiet Harbour II (live)")] == ["review"]


def test_an_added_marker_needs_the_pairing_to_hold():
    # A length that does not agree proposes none, and one beside a corrected spelling waits.
    assert _marked("Sail Out", "Sail Out (live)", lengths=(200, 290_000)) == []
    assert [row[2] for row in _marked("Sial Out", "Sail Out (live)", lengths=(200, 290_000))] == ["review"]


@pytest.mark.parametrize("local", [["Titania Part 1", "Titania Part 2"], ["Titania, Part I", "Titania, Part II"],
                                   ["Titania: Pt. 1", "Titania: Pt. 2"], ["Titania (Part 1)", "Titania (Part 2)"]])
def test_a_named_part_is_never_turned_into_a_bare_number(local):
    # "Part 1" is the preferred way to show a part; MusicBrainz's "(1)" never replaces it. A "Part" index reads
    # ", Part" as written, Roman staying Roman.
    numeral = "I" if "Part I" in local[0] else "1"
    assert [row[2:4] for row in _rows(_album(local, ["Titania (1)", "Titania (2)"], pairing=ORDER_EXACT))] == (
        [] if local[0] == "Titania, Part I" else
        [(f"Titania, Part {numeral}", "part_number"), (f"Titania, Part {numeral.replace('1', '2')}", "part_number")])


def test_a_bare_number_of_another_part_or_title_is_still_proposed():
    assert [row[2] for row in _rows(_album(["Titania Part 1", "Oberon Part 2"], ["Titania (2)", "Titania (2)"],
                                           pairing=ORDER_EXACT))] == ["Titania (2)", "Titania (2)"]


def test_a_release_numbering_a_suites_parts_bare_is_found_and_a_lone_second_take_is_not():
    from music_app.services.musicbrainz_correction_kinds import numbers_parts_bare

    def media(*titles):
        return [{"position": 1, "tracks": [{"position": index, "title": title} for index, title in enumerate(titles, 1)]}]

    assert numbers_parts_bare(media("Titania (1)", "Titania (2)", "Oberon"))
    assert not numbers_parts_bare(media("Titania, Part 1", "Titania, Part 2"))
    assert not numbers_parts_bare(media("Love Song", "Love Song (2)"))
    assert not numbers_parts_bare(media("Titania (2)", "Titania (3)"))


def test_an_album_that_is_one_disc_of_a_release_drops_its_disc_marker_and_takes_the_discs_number():
    # An album title carries no CD number.
    album = {**_album(["Overture", "March"], [], pairing=ORDER_EXACT, disc_position=2,
                      title="Example Ballet Op.7 (CD2)", release_title="Example Ballet Op.7"),
             "media": [{"position": 1, "tracks": [{"position": 1, "title": "Prologue", "artist_credit": [{"name": "Band"}]}]},
                       {"position": 2, "tracks": [{"position": index, "title": title, "artist_credit": [{"name": "Band"}]}
                                                  for index, title in enumerate(["Overture", "March"], start=1)]}]}
    assert _rows(album) == [("album", 0, "Example Ballet Op.7", "edition_suffix", "review"),
                            ("disc_number", 1, "2", "disc_split", "auto"), ("disc_number", 2, "2", "disc_split", "auto")]


def _second_disc(*, tagged=(None, None, None), numbers=(1, 2, 3), **extra):
    """Two songs of a release's second disc and one song of the album's own ("Extra Song"), on one local disc."""
    album = {**_album(["Overture", "March", "Extra Song"], [], disc_position=2,
                      pairing={"match_quality": "order_exact", "pairing": {(1, 1): (2, 1), (1, 2): (2, 2)}}, **extra),
             "media": [{"position": medium, "tracks": [{"position": index, "title": title, "artist_credit": [{"name": "Band"}]}
                                                       for index, title in enumerate(titles, start=1)]}
                       for medium, titles in ((1, ["Prologue"]), (2, ["Overture", "March"]))]}
    if any(tagged):
        album["pairing"]["pairing"] = {(tagged[0], place): remote for (_disc, place), remote in
                                       album["pairing"]["pairing"].items()}
    for track, disc, number in zip(album["tracks"], tagged, numbers):
        track.update(disc_number=disc, track_number=number)
    return album


def _disc_numbers(album):
    return [(row["disc_number"], row["track_number"], row["proposed_value"], row["mode"])
            for row in compare_album(album)["rows"] if row["field"] == "disc_number"]


@pytest.mark.parametrize("tagged", [(None, None, None), (1, 1, 1), (2, 2, 2)])
def test_a_lone_disc_whose_release_has_others_takes_no_disc_number(tagged):
    # One disc in one folder, no other disc of the release in the library: there is no "CD 2" to tell apart.
    assert _disc_numbers(_second_disc(tagged=tagged)) == []


def test_a_disc_of_a_discogs_release_follows_the_same_rule():
    assert _disc_numbers(_second_disc(source="discogs")) == []
    assert _disc_numbers(_second_disc(source="discogs", other_discs_local=True)) == [
        (1, number, "2", "auto") for number in (1, 2, 3)]


@pytest.mark.parametrize("extra", [{"other_discs_local": True}, {"beside_main_album": True}, {"title": "Album (CD2)"}])
def test_every_song_of_a_disc_beside_others_takes_its_number_the_albums_own_too(extra):
    # The library holds another disc of the release, or the album's title, which loses its marker, names the disc.
    assert _disc_numbers(_second_disc(**extra)) == [(1, number, "2", "auto") for number in (1, 2, 3)]
    assert _disc_numbers(_second_disc(tagged=(2, 2, 2), **extra)) == [], "all of them already have it"


def test_an_albums_own_song_without_a_number_or_in_a_folder_of_several_discs_takes_no_disc():
    # No track number addresses it; and beside songs of two discs nothing says whose it is.
    assert _disc_numbers(_second_disc(other_discs_local=True, numbers=(1, 2, 0))) == [(1, 1, "2", "auto"), (1, 2, "2", "auto")]
    album = _second_disc(other_discs_local=True)
    album["pairing"]["pairing"][(1, 1)] = (1, 1)
    album["tracks"][0]["title"] = "Prologue"
    assert _disc_numbers(album) == [(1, 1, "1", "auto"), (1, 2, "2", "auto")]


@pytest.mark.parametrize("release_title, remote, proposed", [
    ("Ostrelvaska", "Ostrelavska", None),  # The album is called so on both sides: the track's title is the slip.
    ("OSTRELVASKA", "Ostrelavska", None),
    ("Ostrelavska", "Ostrelavska", "Ostrelavska"),  # The release's album title does not agree with the files.
    ("Ostrelvaska", "OSTRELVASKA!", "OSTRELVASKA!"),  # The same spelling, written otherwise.
    ("Ostrelvaska", "Harbour Bells", "Harbour Bells"),  # Another title.
])
def test_a_title_track_keeps_the_albums_own_spelling_against_a_small_edit(release_title, remote, proposed):
    album = _album(["Ostrelvaska", "Second"], [remote, "Second"], pairing=ORDER_EXACT, title="Ostrelvaska",
                   release_title=release_title)
    assert next((row["proposed_value"] for row in compare_album(album)["rows"] if row["field"] == "title"), None) == proposed


def test_only_the_track_named_as_the_album_keeps_its_spelling_and_an_approved_change_stays():
    album = _album(["Ostrelvaska", "Secnod"], ["Ostrelavska", "Second"], pairing=ORDER_EXACT, title="Ostrelvaska",
                   release_title="Ostrelvaska")
    titles = [row for row in _rows(album) if row[0] == "title"]
    assert titles == [("title", 2, "Second", "small_edit", "auto")]
    album["approved"] = {("title", 1, 1, "Ostrelvaska", "Ostrelavska")}
    assert [row[1] for row in _rows(album) if row[0] == "title"] == [1, 2]


def test_a_disc_already_numbered_as_the_release_numbers_it_proposes_no_disc_number():
    album = {**_album(["Overture"], [], pairing=ORDER_EXACT, disc_position=2),
             "media": [{"position": 2, "tracks": [{"position": 1, "title": "Overture", "artist_credit": [{"name": "Band"}]}]}]}
    album["tracks"][0]["disc_number"] = 2
    assert _rows(album) == []


def test_a_lone_disc_of_a_one_disc_release_cleans_its_disc_total():
    # The disc total is cleaned too: "disc 1 of 2" on the one-disc edition.
    album = _album(["Overture", "March"], ["Overture", "March"], pairing=ORDER_EXACT)
    for track in album["tracks"]:
        track["total_discs"] = 2
    assert _rows(album) == [("disc_total", 1, "1", "disc_split", "auto"), ("disc_total", 2, "1", "disc_split", "auto")]
    # Negatives: a total of one or none, and one disc of a larger release, keep the tag.
    for total in (1, None):
        for track in album["tracks"]:
            track["total_discs"] = total
        assert _rows(album) == []
    two_discs = {**_album(["Overture"], [], pairing=ORDER_EXACT, disc_position=1),
                 "media": [{"position": 1, "tracks": [{"position": 1, "title": "Overture", "artist_credit": [{"name": "Band"}]}]},
                           {"position": 2, "tracks": [{"position": 1, "title": "Coda", "artist_credit": [{"name": "Band"}]}]}]}
    two_discs["tracks"][0]["total_discs"] = 2
    assert [row for row in _rows(two_discs) if row[0] == "disc_total"] == []


def test_a_suites_parts_numbered_bare_are_proposed_as_named_parts_waiting_for_approval():
    # "Titania (1)" becomes "Titania, Part 1", whatever MusicBrainz numbers.
    suite = ["Titania (1)", "Titania (2)", "Oberon"]
    for remote in (suite, ["Titania (1)", "Titania (2)", "Oberon"]):
        assert _rows(_album(suite, remote, pairing=ORDER_EXACT)) == [
            ("title", 1, "Titania, Part 1", "part_number", "review"), ("title", 2, "Titania, Part 2", "part_number", "review")]
    # A release naming its parts is proposed as it writes them.
    assert [row[2] for row in _rows(_album(suite[:2], ["Titania, Part 1", "Titania, Part 2"], pairing=ORDER_EXACT))] == [
        "Titania, Part 1", "Titania, Part 2"]


def test_a_lone_second_take_or_a_run_not_from_1_keeps_its_number():
    assert _rows(_album(["Love Song", "Love Song (2)"], ["Love Song", "Love Song (2)"], pairing=ORDER_EXACT)) == []
    assert _rows(_album(["Suite (2)", "Suite (3)"], ["Suite (2)", "Suite (3)"], pairing=ORDER_EXACT)) == []


def test_an_album_holding_several_discs_on_one_level_takes_each_tracks_disc_number():
    # Three CDs' tracks in one folder take the disc numbers of the release discs they pair with.
    album = {**_album(["Act One", "Waltz", "Act Two", "Finale"], [], disc_position=None,
                      pairing={"match_quality": "reordered",
                               "pairing": {(1, 1): (1, 1), (1, 2): (1, 2), (1, 3): (2, 1), (1, 4): (2, 2)}}),
             "media": [{"position": medium, "tracks": [{"position": index, "title": title, "artist_credit": [{"name": "Band"}]}
                                                       for index, title in enumerate(titles, start=1)]}
                       for medium, titles in ((1, ["Act One", "Waltz"]), (2, ["Act Two", "Finale"]))]}
    assert [row for row in _rows(album) if row[0] == "disc_number"] == [
        ("disc_number", 3, "2", "disc_split", "auto"), ("disc_number", 4, "2", "disc_split", "auto")]
    # The matcher's own disc number at a place wins.
    album["proposals"] = [{"field": "disc_number", "disc_number": 1, "track_number": 3, "current_value": "1",
                           "proposed_value": "2", "kind": "track_order"}]
    assert sorted((row[1], row[3]) for row in _rows(album) if row[0] == "disc_number") == [
        (3, "track_order"), (4, "disc_split")]


def test_a_release_naming_its_parts_is_proposed_in_its_own_form():
    # Roman numerals and ", " where MusicBrainz writes them so; "Title, Part N" only
    # where MusicBrainz numbers bare or names no part.
    local = ["Sanctuary (1)", "Sanctuary (2)"]
    assert [row[2:4] for row in _rows(_album(local, ["Sanctuary, Part I", "Sanctuary, Part II"], pairing=ORDER_EXACT))] == [
        ("Sanctuary, Part I", "part_number"), ("Sanctuary, Part II", "part_number")]
    assert _rows(_album(["Sanctuary, Part I", "Sanctuary, Part II"], ["Sanctuary, Part I", "Sanctuary, Part II"],
                        pairing=ORDER_EXACT)) == []
    assert [row[2:4] for row in _rows(_album(local, ["Sanctuary", "Sanctuary"], pairing=ORDER_EXACT))] == [
        ("Sanctuary, Part 1", "part_number"), ("Sanctuary, Part 2", "part_number")]


def test_a_suite_the_local_tags_name_keeps_its_name_and_index_and_takes_the_releases_songs():
    # The release lists the songs alone: the suite's number words stay, the song's spelling is corrected.
    local = ["One: Glass Harbor", "Two: Salt Road", "Three: Open Water"]
    assert [row[1:3] for row in _rows(_album(local, ["Glass Harbour", "Salt Road", "Open Water"], pairing=ORDER_EXACT))] == [
        (1, "One: Glass Harbour")]
    # Its name stays too, a bare number becoming Roman.
    local = ["Lantern Field 1 - Glass Harbor", "Lantern Field 2 - Salt Road"]
    assert [row[1:3] for row in _rows(_album(local, ["Glass Harbor", "Salt Road"], pairing=ORDER_EXACT))] == [
        (1, "Lantern Field I - Glass Harbor"), (2, "Lantern Field II - Salt Road")]


def test_a_suite_only_the_release_names_is_taken_with_a_letter_index_read_as_part():
    rows = _rows(_album(["Glass Harbor", "Salt Road"], ["Lantern Field A) Glass Harbor", "Lantern Field B) Salt Road"],
                        pairing=ORDER_EXACT))
    assert [row[1:3] for row in rows] == [(1, "Lantern Field, Part I - Glass Harbor"), (2, "Lantern Field, Part II - Salt Road")]


def test_a_suite_numbered_bare_on_both_sides_takes_roman_numerals():
    assert _rows(_album(["Lantern Field1", "Lantern Field2"], ["Lantern Field 1", "Lantern Field 2"], pairing=ORDER_EXACT)) == [
        ("title", 1, "Lantern Field I", "part_number", "review"), ("title", 2, "Lantern Field II", "part_number", "review")]


def test_number_words_stay_from_whichever_side_writes_them():
    words = ["Lantern Field, Part One", "Lantern Field, Part Two"]
    numbers = ["Lantern Field, Part 1", "Lantern Field, Part 2"]
    assert _rows(_album(words, numbers, pairing=ORDER_EXACT)) == []
    assert [row[2] for row in _rows(_album(numbers, words, pairing=ORDER_EXACT))] == words


def test_a_suite_part_naming_no_song_takes_the_releases_song_after_the_separator_its_suite_uses():
    local = ["Lantern Field I: Glass Harbor", "Lantern Field II"]
    assert [row[1:3] for row in _rows(_album(local, ["Glass Harbor", "Salt Road"], pairing=ORDER_EXACT))] == [
        (2, "Lantern Field II: Salt Road")]


def test_a_suite_written_with_bare_numbers_on_both_sides_takes_roman_numerals_and_a_lone_number_does_not():
    assert [row[2] for row in _rows(_album(["Interlude 1", "Interlude 2"], ["Interlude 1", "Interlude 2"],
                                           pairing=ORDER_EXACT))] == ["Interlude I", "Interlude II"]
    assert _rows(_album(["Interlude 1", "Closing"], ["Interlude 1", "Closing"], pairing=ORDER_EXACT)) == []


def test_placeholder_titles_numbered_like_a_suite_take_the_releases_titles():
    assert [row[2:4] for row in _rows(_album(["Track 1", "Track 2"], ["Glass Harbor", "Salt Road"], pairing=ORDER_EXACT))] == [
        ("Glass Harbor", "placeholder"), ("Salt Road", "placeholder")]


def test_a_flat_album_of_a_two_disc_release_takes_each_discs_number_track_numbers_and_names():
    # A 2-CD release tagged flat 1-5 ("Verse" 1-3, "Chorus" 1-2): disc numbers, the second disc
    # renumbered from 1, and both discs' names, all applied automatically. Applies to every such album.
    pairing = {"match_quality": "reordered",
               "pairing": {(1, number): (1 if number <= 3 else 2, number if number <= 3 else number - 3) for number in range(1, 6)}}
    titles = ["One", "Two", "Three", "Four", "Five"]
    album = {**_album(titles, [], pairing=pairing),
             "media": [{"position": medium, "title": name,
                        "tracks": [{"position": index, "title": title, "artist_credit": [{"name": "Band"}]}
                                   for index, title in enumerate(songs, start=1)]}
                       for medium, name, songs in ((1, "Verse", titles[:3]), (2, "Chorus", titles[3:]))]}
    rows = sorted((row[0], row[1], row[2], row[3], row[4]) for row in _rows(album))
    assert rows == sorted(
        [("disc_number", 4, "2", "disc_split", "auto"), ("disc_number", 5, "2", "disc_split", "auto"),
         ("track_number", 4, "1", "disc_track_number", "auto"), ("track_number", 5, "2", "disc_track_number", "auto")]
        + [("disc_subtitle", number, "Verse", "disc_split", "auto") for number in (1, 2, 3)]
        + [("disc_subtitle", number, "Chorus", "disc_split", "auto") for number in (4, 5)])
    # Tags already written that way propose nothing more.
    for track in album["tracks"]:
        medium, position = pairing["pairing"][(1, track["track_number"])]
        track.update(disc_number=medium, track_number=position, disc_subtitle=["Verse", "Chorus"][medium - 1])
    album["pairing"] = ORDER_EXACT
    assert _rows(album) == []


def _flat_of(discs, *, untagged):
    """A flat folder of a multi-disc release, as MBID Info stores it (2026-12-15): order_exact, every pair stored."""
    pairing, media, tracks, number = {}, [], [], 0
    for medium, (name, count) in enumerate(discs, start=1):
        songs = []
        for position in range(1, count + 1):
            number += 1
            pairing[(1, number)] = (medium, position)
            songs.append({"position": position, "title": f"Song {number}", "artist_credit": [{"name": "Band"}]})
            tracks.append({"disc_number": None if untagged else 1, "track_number": number, "title": f"Song {number}",
                           "artist": "Band"})
        media.append({"position": medium, "title": name, "tracks": songs})
    return {"title": "Album", "artist_name": "Band", "release_title": "Album", "release_credit": "Band",
            "media": media, "tracks": tracks,
            "pairing": {"match_quality": "order_exact", "track_order_differs": False, "pairing": pairing}}


@pytest.mark.parametrize("untagged", [True, False])
@pytest.mark.parametrize("discs", [(("Verse", 13), ("Chorus", 10)), (("Act I", 9), ("Act II", 8), ("Act III", 12))])
def test_a_flat_folder_stored_order_exact_takes_every_discs_number_name_and_track_numbers(discs, untagged):
    # The Capture case (13 + 10) and a three-disc ballet, untagged or tagged disc 1.
    rows = compare_album(_flat_of(discs, untagged=untagged))["rows"]
    by_field = {}
    for row in rows:
        assert row["mode"] == "auto"
        by_field.setdefault(row["field"], {})[row["track_number"]] = row["proposed_value"]
    first = discs[0][1]
    expected_discs, expected_numbers, expected_names, number = {}, {}, {}, 0
    for medium, (name, count) in enumerate(discs, start=1):
        for position in range(1, count + 1):
            number += 1
            expected_names[number] = name
            if untagged or medium > 1:
                expected_discs[number] = str(medium)
            if medium > 1:
                expected_numbers[number] = str(position)
    assert by_field.get("disc_number") == expected_discs
    assert by_field.get("track_number") == expected_numbers
    assert by_field.get("disc_subtitle") == expected_names
    assert by_field["track_number"][first + 1] == "1" and set(by_field) == {"disc_number", "track_number", "disc_subtitle"}


def test_a_title_and_its_credit_are_separate_changes_and_the_credit_comes_from_musicbrainz():
    # Each row is a change of its own. Writing the title without "(feat. …)" leaves the credit
    # row proposing "A feat. B" from the release's credit, so the featured names are never lost.
    credit = [{"name": "Band", "artist_name": "Band", "join_phrase": " feat. "},
              {"name": "Guest Singer", "artist_name": "Guest Singer", "join_phrase": ""}]

    def album(title):
        built = _album([title], ["Song"], pairing=ORDER_EXACT)
        built["media"][0]["tracks"][0]["artist_credit"] = credit
        return built

    before = {(row[0], row[2]) for row in _rows(album("Song (feat. Guest Singer)"))}
    assert before == {("title", "Song"), ("artist", "Band feat. Guest Singer")}
    after = {(row[0], row[2]) for row in _rows(album("Song"))}
    assert after == {("artist", "Band feat. Guest Singer")}, "the title written alone: the credit row is unchanged"


def _with_extras(numbers, pairing=ORDER_EXACT):
    """Seven release songs held in order, then the album's own extras (on no release) at ``numbers``."""
    songs = [f"Song {index}" for index in range(1, 8)]
    album = _album(songs + [f"Extra {number}" for number in numbers], songs, pairing=pairing)
    for track, number in zip(album["tracks"][7:], numbers):
        track["track_number"] = number
    return album


@pytest.mark.parametrize("numbers,renumbered", [
    ([12], [(12, "8")]),
    ([12, 13], [(12, "8"), (13, "9")]),
    ([12, 15], [(12, "8"), (15, "9")]),
])
def test_an_extra_after_a_gap_in_the_numbering_is_renumbered_to_follow_the_release_automatically(numbers, renumbered):
    # The album's own song numbered past a gap (7, then 12) follows the last track: shown at once, undone in the
    # Edits Queue.
    assert [(row[1], row[2]) for row in _rows(_with_extras(numbers))
            if row[0] == "track_number"] == renumbered
    assert {row[3:] for row in _rows(_with_extras(numbers))} == {("disc_track_number", "auto")}


@pytest.mark.parametrize("album", [
    _with_extras([8]),  # no gap
    _with_extras([12], pairing={"match_quality": "ambiguous", "pairing": {}}),  # no certain pairing
    _with_extras([12], pairing=None),  # not re-checked yet
], ids=["no-gap", "ambiguous", "unpaired"])
def test_no_renumber_without_a_gap_or_a_certain_pairing(album):
    assert [row for row in _rows(album) if row[0] == "track_number"] == []


def test_a_gap_a_missing_release_song_leaves_is_kept():
    # Local 1-7 and 12 of a 12-song release: track 12 is the release's 12th, not an extra.
    songs = [f"Song {index}" for index in range(1, 13)]
    album = _album(songs[:7] + ["Song 12"], songs, pairing=ORDER_EXACT)
    album["tracks"][7]["track_number"] = 12
    assert [row for row in _rows(album) if row[0] == "track_number"] == []


def _with_duplicate_extras(pairing=ORDER_EXACT):
    """Ten release songs held in order on an untagged disc, then two of the album's own songs tagged 1 and 2 again."""
    songs = [f"Song {index}" for index in range(1, 11)]
    album = _album(songs + ["Night One (Bonus Track)", "Night Two (Bonus Track)"], songs, pairing=pairing)
    for track_id, track in enumerate(album["tracks"], start=101):
        track.update(disc_number=None, track_id=track_id)
    album["tracks"][10]["track_number"], album["tracks"][11]["track_number"] = 1, 2
    return album


def _renumbers(album):
    return [(row["disc_number"], row["track_number"], row["current_value"], row["proposed_value"],
             row.get("local_track_id"), row["kind"], row["mode"])
            for row in compare_album(album)["rows"] if row["field"] == "track_number"]


def test_the_albums_own_songs_tagged_with_a_release_songs_number_follow_the_last_track():
    # Two tracks at one place: the one whose title is the release song's pairs, the other is the album's own song,
    # renumbered after the last track held. Its row names its track, as its place names two.
    assert _renumbers(_with_duplicate_extras()) == [
        (1, 1, "1", "11", 111, "disc_track_number", "auto"), (1, 2, "2", "12", 112, "disc_track_number", "auto")]


def test_a_release_song_sharing_its_number_with_an_extra_takes_its_own_corrections_on_its_own_track():
    album = _with_duplicate_extras()
    album["tracks"][0]["title"] = "song 1"
    [row] = [row for row in compare_album(album)["rows"] if row["field"] == "title"]
    assert (row["track_number"], row["proposed_value"], row["local_track_id"]) == (1, "Song 1", 101)


@pytest.mark.parametrize("pairing", [None, {"match_quality": "ambiguous", "pairing": {}}], ids=["unpaired", "ambiguous"])
def test_no_duplicate_renumber_without_a_certain_pairing(pairing):
    assert _renumbers(_with_duplicate_extras(pairing)) == []


def test_two_tracks_at_one_place_neither_the_release_songs_stay_unpaired():
    album = _with_duplicate_extras()
    album["tracks"][0]["title"] = "Another Song"
    assert [row for row in compare_album(album)["rows"] if row["track_number"] == 1] == []


def _extra_modes(album):
    return [mode for *_row, mode in _renumbers(album)]


def test_an_own_song_as_long_as_a_release_track_is_never_renumbered_by_itself():
    # It may be that track's file, left unpaired: its number waits. One of another length is the album's own song.
    album = _perfect(_with_duplicate_extras())
    assert _extra_modes(album) == ["review", "review"]
    album["tracks"][10]["duration_seconds"] = album["tracks"][11]["duration_seconds"] = 90
    assert _extra_modes(album) == ["auto", "auto"]


def test_own_songs_in_another_folder_than_the_albums_wait_and_those_in_its_folder_follow_the_last_track():
    album = _with_duplicate_extras()
    for index, track in enumerate(album["tracks"]):
        track["folder_key"] = "band/album" if index < 10 else "band/single"
    assert _extra_modes(album) == ["review", "review"]
    for track in album["tracks"]:
        track["folder_key"] = "band/album"
    assert _extra_modes(album) == ["auto", "auto"]


def _two_copies():
    """Six release songs held twice under one album, the second copy numbering two of its titles its own way; the
    stored pairing names every file at its release song."""
    songs = [f"Tide Hymn {index}" for index in range(1, 7)]
    again = ["Tide Hymn II" if title.endswith(" 2") else "Tide Hymn III" if title.endswith(" 3") else title
             for title in songs]
    album = _album(songs + again, songs, pairing=ORDER_EXACT)
    for track_id, track in enumerate(album["tracks"], start=101):
        track.update(disc_number=None, track_id=track_id, track_number=(track_id - 101) % 6 + 1)
    album["pairing_entries"] = [_entry((track_id - 101) % 6 + 1, (track_id - 101) % 6 + 1, track_id)
                                for track_id in range(101, 113)]
    return album


def test_two_copies_of_an_album_keep_their_numbers_where_their_titles_differ():
    # A file the stored pairing names is that release song: never the album's own song numbered after the last track.
    assert _renumbers(_two_copies()) == []


def test_an_extra_song_at_a_copys_place_still_follows_the_last_track():
    album = _two_copies()
    album["tracks"].append({"disc_number": None, "track_number": 2, "title": "Night One (Bonus Track)",
                            "artist": "Band", "track_id": 120})
    assert _renumbers(album) == [(1, 2, "2", "7", 120, "disc_track_number", "auto")]


def test_an_automatic_number_another_file_keeps_waits_for_approval():
    # A flat album of a two-disc release: its fourth song is the first of disc 2, where the album's own song,
    # tagged disc 2 track 1 and on no release, keeps that number.
    pairing = {"match_quality": "reordered",
               "pairing": {(1, number): (1 if number <= 3 else 2, number if number <= 3 else number - 3) for number in range(1, 6)}}
    titles = ["One", "Two", "Three", "Four", "Five"]
    album = {**_album(titles, [], pairing=pairing),
             "media": [{"position": medium, "tracks": [{"position": index, "title": title, "artist_credit": [{"name": "Band"}]}
                                                       for index, title in enumerate(songs, start=1)]}
                       for medium, songs in ((1, titles[:3]), (2, titles[3:]))]}
    album["tracks"].append({"disc_number": 2, "track_number": 1, "title": "Harbour Talk", "artist": "Band"})
    assert sorted((number, proposed, mode) for _disc, number, _current, proposed, _id, _kind, mode in _renumbers(album)) == [
        (4, "1", "review"), (5, "2", "auto")]


def _entry(place, release_position, track_id, **extra):
    """One track_pairing entry as the matcher stores it: the track's place, its release track, and its file."""
    return {"disc_number": 1, "track_number": place, "release_disc": 1, "release_position": release_position,
            "local_track_id": track_id, **extra}


def _untagged_reordered():
    """Four files with no disc or track tags, their order read from their names ("(01) - ..."), the release holding
    them in another order: the matcher's track_order proposals name each file's place."""
    album = _album(["Moon Road", "Harbor Lights", "Low Tide", "Glass Field"],
                   ["Harbor Lights", "Moon Road", "Low Tide", "Glass Field"],
                   pairing={"match_quality": "reordered", "pairing": {}})
    for track_id, track in enumerate(album["tracks"], start=201):
        track.update(disc_number=None, track_number=None, track_id=track_id)
    album["pairing_entries"] = [_entry(1, 2, 201), _entry(2, 1, 202), _entry(3, 3, 203), _entry(4, 4, 204)]
    album["proposals"] = [_proposal("track_number", "", str(new), "track_order", disc=1, track=place)
                          for place, new in ((1, 2), (2, 1), (3, 3), (4, 4))]
    return album


def test_untagged_tracks_pair_by_their_files_and_their_order_rows_name_their_tracks():
    rows = compare_album(_untagged_reordered())["rows"]
    assert [(row["track_number"], row["current_value"], row["proposed_value"], row.get("local_track_id"), row["kind"])
            for row in rows] == [(1, "", "2", 201, "track_order"), (2, "", "1", 202, "track_order"),
                                 (3, "", "3", 203, "track_order"), (4, "", "4", 204, "track_order")]


def test_a_track_paired_by_its_file_takes_its_corrections_at_its_place():
    album = _untagged_reordered()
    album["tracks"][0]["title"] = "moon road"
    [row] = [row for row in compare_album(album)["rows"] if row["field"] == "title"]
    assert (row["track_number"], row["proposed_value"], row["local_track_id"]) == (1, "Moon Road", 201)


def _merged_suite(last_titles=("Opening", "Finale")):
    """Four songs in place, then two files the release holds as one track, "The Crown": the matcher's merged join."""
    songs = ["Song 1", "Song 2", "Song 3", "Song 4"]
    album = _album(songs + list(last_titles), songs + ["The Crown"], pairing=ORDER_EXACT)
    for track_id, track in enumerate(album["tracks"], start=301):
        track["track_id"] = track_id
    album["pairing_entries"] = [_entry(place, place, 300 + place) for place in range(1, 5)] + [
        _entry(5, 5, 305, joined="merged", length_delta_s=-7.0), _entry(6, 5, 306, joined="merged", length_delta_s=-7.0)]
    return album


def test_files_the_release_holds_as_one_track_are_named_as_its_parts_automatically():
    rows = [row for row in compare_album(_merged_suite())["rows"] if row["field"] == "title"]
    assert [(row["track_number"], row["proposed_value"], row["kind"], row["mode"]) for row in rows] == [
        (5, "The Crown I: Opening", "suite_part", "auto"), (6, "The Crown II: Finale", "suite_part", "auto")]


def test_parts_already_named_for_the_suite_keep_their_titles():
    album = _merged_suite(("The Crown I: Opening", "The Crown, Part 2"))
    assert [row for row in compare_album(album)["rows"] if row["field"] == "title"] == []


def test_a_matchers_own_track_number_at_the_place_wins_over_the_gap_renumber():
    album = _with_extras([12])
    album["proposals"] = [{**_proposal("track_number", "12", "10", "track_order", disc=1, track=12), "extra": True}]
    assert [row[1:4] for row in _rows(album) if row[0] == "track_number"] == [(12, "10", "track_order")]


@pytest.mark.parametrize("release_credit,album_row", [
    # The album artist is the release's own credit: both names where it names them,
    ("Robin Example & Casey Sample", ("album_artist", 0, "Robin Example & Casey Sample", "album_artist_joined", "auto")),
    # and Various Artists only where the release itself says so.
    ("Various Artists", ("album_artist", 0, "Various Artists", "album_artist_renamed", "review")),
])
def test_a_promo_split_between_two_artists_takes_each_tracks_artist_and_the_releases_album_credit(release_credit, album_row):
    # Tagged as one artist's album; the release credits each track to one of two artists.
    songs = ["Sail Out", "Harbour Song", "Last Light", "Low Tide"]
    album = _perfect(_album(songs, songs, pairing=ORDER_EXACT, artist_name="Robin Example", release_credit=release_credit))
    for track, name in zip(album["media"][0]["tracks"], ["Robin Example", "Casey Sample"] * 2):
        track["artist_credit"] = [{"name": name}]
    album["tracks"] = [{**track, "artist": "Robin Example"} for track in album["tracks"]]
    assert _rows(album) == [album_row,
                            ("artist", 2, "Casey Sample", "track_artist_renamed", "auto"),
                            ("artist", 4, "Casey Sample", "track_artist_renamed", "auto")]


@pytest.mark.parametrize(("tagged", "released", "expected"), [
    # Two titles on each other's songs, of one length or not: one change of the order, never two renames.
    (["Night Tide", "Copper Bay", "Last Light"], ["Copper Bay", "Night Tide", "Last Light"],
     [(1, "Copper Bay", "track_order", "review"), (2, "Night Tide", "track_order", "review")]),
    # Titles near enough to pass for a spelling change nothing by themselves either.
    (["Song 2", "Song 1", "Last Light"], ["Song 1", "Song 2", "Last Light"],
     [(1, "Song 1", "track_order", "review"), (2, "Song 2", "track_order", "review")]),
    # A reworded title among them belongs to the same change.
    (["Night Tide", "The Bay of Copper", "Last Light"], ["Copper Bay", "Night Tide", "Last Light"],
     [(1, "Copper Bay", "track_order", "review"), (2, "Night Tide", "track_order", "review")]),
    # Three in a round, and a spelling elsewhere that is no part of it.
    (["Night Tide", "Low Water", "Copper Bay", "last light"], ["Copper Bay", "Night Tide", "Low Water", "Last Light"],
     [(1, "Copper Bay", "track_order", "review"), (2, "Night Tide", "track_order", "review"),
      (3, "Low Water", "track_order", "review"), (4, "Last Light", "case", "auto")]),
    # One song's title given to two: that rename waits, and nothing else changes its place.
    (["Night Tide", "Night Tide", "Last Light"], ["Copper Bay", "Night Tide", "Last Light"],
     [(1, "Copper Bay", "track_title", "review")]),
    # The song's own file, its title in other capitals, stands on no other song: it applies.
    (["Night Tide", "night tide", "Last Light"], ["Copper Bay", "Night Tide", "Last Light"],
     [(1, "Copper Bay", "track_title", "review"), (2, "Night Tide", "case", "auto")]),
])
def test_titles_on_each_others_songs_are_one_waiting_track_order_change(tagged, released, expected):
    album = _perfect(_album(tagged, released, pairing=ORDER_EXACT))
    assert [(row["track_number"], row["proposed_value"], row["kind"], row["mode"])
            for row in compare_album(album)["rows"] if row["field"] == "title"] == expected


_TRACK_ORDER = ("track_order", "review")


def _title_kinds(tagged, released, **match):
    album = _perfect(_album(tagged, released, pairing=ORDER_EXACT, **match))
    return {row["track_number"]: (row["kind"], row["mode"]) for row in compare_album(album)["rows"] if row["field"] == "title"}


def test_titles_written_another_way_on_each_others_songs_are_one_track_order_change():
    # Without its "The", in another spelling, and by the name the release gives in brackets.
    tagged = ["Field of Lanterns", "Ferryman", "Road of Glass", "Low Water", "Copper Anna", "Shadow of The Tide Line Choir"]
    released = ["Road of Glass", "The Field of Lanterns", "The Ferryman", "Low Water", "Shadow Ov the Tideline Choir",
                "Quiet Bell (Copper Anna)"]
    album = _perfect(_album(tagged, released, pairing=ORDER_EXACT))
    result = compare_album(album)
    assert [(row["track_number"], row["proposed_value"], row["kind"], row["mode"]) for row in result["rows"]
            if row["field"] == "title"] == [(number, released[number - 1], *_TRACK_ORDER) for number in (1, 2, 3, 5, 6)]
    assert result["review_whole"] is False, "listed by its one track order"


@pytest.mark.parametrize(("tagged", "released"), [
    # A live and a studio take of one song.
    (["Night Tide (Live in the Harbour)", "The Night Tide"], ["Night Tide", "Night Tide (Live)"]),
    (["The Night Tide (Live)", "Ferryman"], ["The Ferryman", "Night Tide"]),
    # Two parts of one song.
    (["Harbour Suite (Pt. II)", "The Harbour Suite Pt. I"], ["Harbour Suite, Part 1", "Harbour Suite, Part 2"]),
    (["The Harbour Suite, Part 2", "Ferryman"], ["The Ferryman", "Harbour Suite, Part 1"]),
    # Two release songs with nearly the same title: on either of them, and where the tag could be either.
    (["Harbour Ligts", "Harbour Lihgt"], ["Harbour Lights", "Harbour Light"]),
    (["Harbour Ligts", "Ferryman", "Low Water"], ["The Ferryman", "Harbour Lights", "Harbour Light"]),
    # A version's words in brackets are no song's name, and one word there is a part's.
    (["Radio Edit", "Ferryman"], ["The Ferryman", "Copper Bay (Radio Edit)"]),
    (["Finale", "Ferryman"], ["The Ferryman", "Copper Bay (Finale)"]),
    # The other song's file holds that song, spelled otherwise: nothing is crossed.
    (["Field of Lanterns", "A Field of Lanterns"], ["Copper Bay", "The Field of Lanterns"]),
])
def test_a_title_that_may_be_another_take_part_or_song_makes_no_track_order(tagged, released):
    assert "track_order" not in {kind for kind, _mode in _title_kinds(tagged, released).values()}


@pytest.mark.parametrize("match", [{"certain_match": True}, {"certain_match": False, "partial_match": "partial"}])
def test_a_title_read_as_another_song_is_never_automatic(match):
    kinds = _title_kinds(["Ferryman", "Copper Bay", "Low Water", "Last Light"],
                         ["Quiet Bell (Copper Bay)", "The Ferryman", "Low Water", "Last Light"], **match)
    assert kinds == {1: _TRACK_ORDER, 2: _TRACK_ORDER}


@pytest.mark.parametrize("kind", [None, "sequence_title"])
@pytest.mark.parametrize("match", [
    {"pairing": {"match_quality": "ambiguous", "pairing": {}}},
    {"pairing": ORDER_EXACT, "certain_match": False},
    {"pairing": ORDER_EXACT, "certain_match": True},
])
def test_a_change_of_capitals_alone_is_never_asked_about(match, kind):
    # Beside titles that send the album to review whole, whatever the match and whatever the change is listed as.
    album = _album(["night tide", "Older Song", "Another One"], ["Night Tide", "Copper Bay", "Low Water"],
                   title="the harbour field", release_title="The Harbour Field", artist_name="copper tide",
                   release_credit="Copper Tide", proposals=[
                       _proposal("title", "night tide", "Night Tide", kind, disc=1, track=1),
                       _proposal("artist", "band", "Band", None, disc=1, track=1)], **match)
    modes = {(row["field"], row["track_number"]): row["mode"] for row in compare_album(album)["rows"]}
    asked = {("album", 0), ("album_artist", 0), ("title", 1), ("artist", 1)}
    assert {place: modes[place] for place in asked} == dict.fromkeys(asked, "auto")


def test_a_change_of_capitals_the_user_took_back_is_not_applied_again():
    change = ("title", 1, 1, "night tide", "Night Tide")
    album = _album(["night tide"], ["Night Tide"], pairing=ORDER_EXACT, exceptions={change: "removed_correction"})
    assert [row["mode"] for row in compare_album(album)["rows"]] == ["review"]


def test_an_album_whose_titles_are_swapped_is_listed_by_its_track_order_unless_another_title_is_new_too():
    swapped = compare_album(_perfect(_album(["Night Tide", "Copper Bay"], ["Copper Bay", "Night Tide"], pairing=ORDER_EXACT)))
    assert [row["kind"] for row in swapped["rows"]] == ["track_order"] * 2 and swapped["review_whole"] is False
    # A title beside them that is no song of the release keeps the album whole.
    songs = ["Copper Bay", "Night Tide", "Low Water", "Last Light"]
    mixed = compare_album(_perfect(_album(["Night Tide", "Copper Bay", "Bonus 3", "Last Light"], songs, pairing=ORDER_EXACT)))
    assert mixed["review_whole"] is True and {row["mode"] for row in mixed["rows"]} == {"review"}


@pytest.mark.parametrize("match", [{"certain_match": True}, {"certain_match": False, "partial_match": "partial"}])
def test_a_song_placed_by_its_length_alone_waits_for_its_title_also_on_a_certain_match(match):
    from music_app.services.musicbrainz_correction_kinds import paired_tracks, perfect_match

    album = _perfect(_album(["Copper Bay", "Night Tide", "Low Water", "Last Light", "Bonus 5"],
                            ["Copper Bay", "Night Tide", "Low Water", "Last Light", "Quiet Harbour"], pairing=ORDER_EXACT,
                            **match))
    result = compare_album(album)
    assert [(row["track_number"], row["proposed_value"], row["kind"], row["mode"]) for row in result["rows"]
            if row["field"] == "title"] == [(5, "Quiet Harbour", "track_title", "review")]
    # Shown while it waits: on a certain match every value is, on another its song's length proves it.
    assert match["certain_match"] or [row["pair_proven"] for row in result["rows"] if row["field"] == "title"] == [True]
    assert not perfect_match(album, "order_exact", paired_tracks(album)), "its title disagrees: no perfect match"


def _with_lengths(lengths, pairing=ORDER_EXACT):
    """Seven release songs held in order, then the album's own extra; each track's length in seconds."""
    songs = [f"Song {index}" for index in range(1, 8)]
    album = _album(songs + ["Prelude Fragment"], songs, pairing=pairing)
    for track, seconds in zip(album["tracks"], lengths):
        track["duration_seconds"] = seconds
    return album


def test_a_file_with_no_audio_is_proposed_for_deletion_and_always_waits():
    # The scan read no audio from it (length 0): its track will be deleted once approved and written.
    rows = [row for row in compare_album(_with_lengths([180] * 7 + [0]))["rows"] if row["kind"] == "broken_file"]
    assert [(row["field"], row["disc_number"], row["track_number"], row["current_value"], row["proposed_value"],
             row["mode"]) for row in rows] == [("file", 1, 8, "Prelude Fragment", "delete", "review")]
    assert "broken_file" not in AUTO_KINDS


@pytest.mark.parametrize("seconds", [None, 1, 180])
def test_a_file_with_audio_or_an_unknown_length_is_never_proposed_for_deletion(seconds):
    assert not [row for row in compare_album(_with_lengths([180] * 7 + [seconds]))["rows"]
                if row["kind"] == "broken_file"]


def test_a_broken_file_is_proposed_whatever_the_pairing():
    # The pairing decides the album's other rows; a file with no audio is broken on any of them.
    for pairing in (ORDER_EXACT, {"match_quality": "ambiguous", "pairing": {}}, None):
        assert [row["track_number"] for row in compare_album(_with_lengths([180] * 7 + [0], pairing))["rows"]
                if row["kind"] == "broken_file"] == [8]


def test_a_broken_file_the_user_removed_from_the_queue_is_not_proposed_again():
    album = _with_lengths([180] * 7 + [0])
    album["exceptions"] = {("file", 1, 8, "Prelude Fragment", "delete"): "removed_correction"}
    assert not [row for row in compare_album(album)["rows"] if row["kind"] == "broken_file"]


def test_a_cue_sheets_track_is_never_proposed_for_deletion():
    # It has no file of its own: its length comes from the sheet, and its image holds the album's other songs.
    album = _with_lengths([180] * 7 + [0])
    album["tracks"][7]["cue"] = True
    assert not [row for row in compare_album(album)["rows"] if row["kind"] == "broken_file"]


def _two_artist_split(pairing=ORDER_EXACT, changes=None):
    """Four songs tagged as one artist's; the release credits songs 2 and 4 to a wholly different artist."""
    songs = ["Sail Out", "Harbour Song", "Last Light", "Low Tide"]
    album = _perfect(_album(songs, songs, pairing=pairing, artist_name="Robin Example", release_credit="Robin Example"))
    for track, name in zip(album["media"][0]["tracks"], ["Robin Example", "Мастер Пример"] * 2):
        track["artist_credit"] = [{"name": name}]
    album["tracks"] = [{**track, "artist": "Robin Example"} for track in album["tracks"]]
    for (index, field), value in (changes or {}).items():
        album["tracks"][index][field] = value
    return album


def _artist_modes(album):
    return {(row[1], row[4]) for row in _rows(album) if row[0] in ("artist", "album_artist")}


@pytest.mark.parametrize("pairing", [
    ORDER_EXACT, {"match_quality": "reordered", "pairing": {(1, n): (1, n) for n in range(1, 5)}}])
def test_every_artist_change_from_a_perfect_match_applies_with_undo(pairing):
    # Every song pairs, in any order, and agrees on title and length: the release's credits apply.
    assert _artist_modes(_two_artist_split(pairing)) == {(2, "auto"), (4, "auto")}


@pytest.mark.parametrize("album", [
    _two_artist_split(changes={(2, "duration_seconds"): 260}),  # one length differs
    _two_artist_split(changes={(0, "title"): "Sail Away Tonight"}),  # one title differs
    _two_artist_split(changes={(1, "duration_seconds"): None}),  # one length unknown
    _two_artist_split({"match_quality": "ambiguous", "pairing": {}}),
    _two_artist_split(None),  # not paired yet
], ids=["length", "title", "unknown-length", "ambiguous", "unpaired"])
def test_an_artist_change_from_a_less_than_perfect_match_waits(album):
    assert {mode for _track, mode in _artist_modes(album)} <= {"review"}


def test_an_album_track_the_release_lacks_makes_the_match_imperfect():
    album = _two_artist_split()
    album["tracks"].append({"disc_number": 1, "track_number": 5, "title": "Hidden Song", "artist": "Robin Example",
                            "duration_seconds": 200})
    assert _artist_modes(album) == {(2, "review"), (4, "review")}


def test_a_question_mark_title_filled_from_the_release_renames_its_file():
    # A "?" title is no title: the release's title fills it, and the written fill names the "NN - " file.
    from music_app.services.musicbrainz_corrections_write import file_renames

    album = _perfect(_album(["Opening", "?"], ["Opening", "Amoevha"], pairing=ORDER_EXACT))
    [row] = compare_album(album)["rows"]
    # Its kind is a placeholder fill once "?" reads as no title; the rename follows any written title.
    assert (row["field"], row["current_value"], row["proposed_value"]) == ("title", "?", "Amoevha")
    album["rows"] = [row]
    album["tracks"][1]["path"] = "C:\\fixture\\Album\\09 -  .mp3"
    assert file_renames(album, exists=lambda _path: False) == [
        ("C:\\fixture\\Album\\09 -  .mp3", "C:\\fixture\\Album\\09 - Amoevha.mp3")]
def test_a_lone_disc_tagged_disc_1_of_2_keeps_the_one_disc_edition_it_equals():
    """G-ROW-23: the one-disc edition is the album, and its disc
    total is then cleaned (above)."""
    from music_app.services.musicbrainz_release_identity import preferred_release

    songs = [(f"Harbour Song {number}", 180 + number) for number in range(1, 10)]
    tracks = [{"title": title, "duration_seconds": seconds, "disc_number": 1, "track_number": number, "total_discs": 2}
              for number, (title, seconds) in enumerate(songs, start=1)]
    medium = lambda position, items: {"position": position, "tracks": [
        {"position": number, "title": title, "length": seconds * 1000} for number, (title, seconds) in enumerate(items, start=1)]}
    one_disc = {"id": "one", "title": "Harbour Lights", "date": "2001", "media": [medium(1, songs)]}
    two_discs = {"id": "two", "title": "Harbour Lights", "date": "2000",
                 "media": [medium(1, songs), medium(2, [(f"Evening {number}", 200) for number in range(1, 9)])]}
    album = {"title": "Harbour Lights", "year": 2001, "tracks": tracks}
    assert preferred_release(album, two_discs, [two_discs, one_disc], ("Example Band",)) == one_disc
    assert preferred_release(album, one_disc, [two_discs, one_disc], ("Example Band",)) is None


_BONUS = {"album_key": "bonus-nine-nights", "release_mbid": "rel-two-discs", "disc_position": 2}


def test_a_local_bonus_disc_of_the_album_is_one_item_that_always_waits():
    # Another local album is disc 2 of this album's edition: one row on this album adds it, never by itself.
    from music_app.services.musicbrainz_correction_kinds import AUTO_KINDS, PERFECT_MATCH_AUTO_KINDS

    album = _perfect(_album(["Sail Out", "Low Tide"], ["Sail Out", "Low Tide"], pairing=ORDER_EXACT,
                            bonus_discs=[_BONUS]))
    [row] = compare_album(album)["rows"]

    assert (row["field"], row["disc_number"], row["track_number"], row["current_value"], row["proposed_value"],
            row["kind"], row["mode"]) == ("bonus_disc", 0, 0, "bonus-nine-nights", "rel-two-discs:2",
                                          "bonus_disc_of_album", "review")
    assert "bonus_disc_of_album" not in AUTO_KINDS | PERFECT_MATCH_AUTO_KINDS


def test_each_local_bonus_disc_is_its_own_item():
    second = {"album_key": "bonus-ten-mornings", "release_mbid": "rel-three-discs", "disc_position": 3}
    album = _album(["Sail Out"], ["Sail Out"], pairing=ORDER_EXACT, bonus_discs=[_BONUS, second])

    assert [(row[0], row[2]) for row in _rows(album)] == [("bonus_disc", "rel-two-discs:2"),
                                                          ("bonus_disc", "rel-three-discs:3")]


def test_a_bonus_disc_album_proposes_no_disc_rows_of_its_own_while_its_item_waits():
    # Disc 2 of the main album's edition: its disc number, subtitle and track numbers come with the main album's
    # item. Once that item is dismissed it is its own album again, disc 2 of the edition.
    def bonus_album(**extra):
        album = _album(["Evening One", "Evening Two"], [], pairing=ORDER_EXACT, disc_position=2, **extra)
        album["media"] = [{"position": 1, "tracks": [{"position": 1, "title": "Sail Out"}]},
                          {"position": 2, "title": "Nine Nights After", "tracks": [
                              {"position": index, "title": title, "artist_credit": [{"name": "Band"}]}
                              for index, title in enumerate(["Evening One", "Evening Two"], start=1)]}]
        return album

    disc_fields = {"disc_number", "disc_subtitle", "track_number"}
    assert {row[0] for row in _rows(bonus_album(beside_main_album=True))} >= {"disc_number", "disc_subtitle"}
    assert not {row[0] for row in _rows(bonus_album(bonus_disc_waiting=True))} & disc_fields


def test_the_songs_of_a_joined_disc_are_proposed_the_name_musicbrainz_gives_that_disc():
    def names(disc_title, **changes):
        album = _album(["Sail Out", "Low Tide"], ["Sail Out", "Low Tide"], pairing=ORDER_EXACT, joined_discs=[
            {"track_ids": [31], "disc_title": disc_title, "bonus_title": "Album (Bonus CD)", "main_title": "Album",
             "joined_under": "Album", "edition": None, **changes}])
        for track, track_id in zip(album["tracks"], (11, 12)):
            track.update(track_id=track_id, disc_number=None)
        # Tagged from 1 again and without a disc number, as the album's own songs are.
        album["tracks"].append({"track_id": 31, "disc_number": None, "track_number": 1, "title": "Evening One",
                                "artist": "Band"})
        return [(row["local_track_id"], row["current_value"], row["proposed_value"], row["kind"])
                for row in compare_album(album)["rows"] if row["field"] == "disc_subtitle"]

    assert names("Nine Nights After") == [(31, "", "Nine Nights After", "disc_split")], "its own song alone"
    assert names("Bonus CD") == [], "a label is no name"
    assert names("Nine Nights After", bonus_title="Harbour Tapes") == [], "headed by a name of its own"
    assert names("Harbour Tapes", bonus_title="Harbour Tapes") == [(31, "", "Harbour Tapes", "disc_split")]


def _joined_disc_album(paired):
    """An album whose second disc, tagged as disc 1 from 1 again, is joined to it."""
    album = _album(["Sail Out", "Low Tyde"], ["Sail Out", "Low Tide"], pairing=ORDER_EXACT, certain_match=True,
                   disc_position=1, other_discs_local=True, joined_discs=[
                       {"track_ids": [31, 32], "disc_title": "", "bonus_title": "Album CD2", "main_title": "Album",
                        "joined_under": "Album", "edition": None}])
    album["media"].append({"position": 2, "tracks": [
        {"position": 1, "title": "Evening One", "artist_credit": [{"name": "Band"}]},
        {"position": 2, "title": "Evening Two", "artist_credit": [{"name": "Band"}]}]})
    for track, track_id in zip(album["tracks"], (11, 12)):
        track["track_id"] = track_id
    album["tracks"] += [{"track_id": 31, "disc_number": 1, "track_number": 1, "title": "Evening One", "artist": "Band"},
                        {"track_id": 32, "disc_number": 1, "track_number": 2, "title": "Evenyng Two", "artist": "Band"}]
    album["pairing_entries"] = [_entry(1, 1, 11), _entry(2, 2, 12)] + (
        [_entry(1, 1, 31, release_disc=2), _entry(2, 2, 32, release_disc=2)] if paired else [])
    return [(row.get("local_track_id"), row["field"], row["proposed_value"]) for row in compare_album(album)["rows"]]


def test_the_songs_of_a_joined_disc_keep_their_numbers_and_the_albums_songs_their_corrections():
    rows = _joined_disc_album(paired=False)
    assert [row for row in rows if row[1] == "track_number"] == [], "numbered from 1 again on a disc of their own"
    assert (12, "title", "Low Tide") in rows, "a joined song at its place takes nothing from the album's own song"
    assert [row for row in rows if row[0] in (31, 32)] == [], "on no known release: nothing to correct"


def test_the_songs_of_a_joined_disc_of_the_albums_own_release_are_corrected_as_that_disc():
    rows = _joined_disc_album(paired=True)
    assert [row for row in rows if row[0] in (31, 32)] == [
        (32, "title", "Evening Two"), (31, "disc_number", "2"), (32, "disc_number", "2")]
    assert (12, "title", "Low Tide") in rows
    assert [row for row in rows if row[1] == "track_number"] == []


@pytest.mark.parametrize("matched", [True, False], ids=["a disc of the album's release", "a disc of no known release"])
def test_a_joined_disc_beside_two_copies_with_different_titles_and_an_own_song_at_their_place(matched):
    """The copies keep their numbers and the album's own song follows its last track, by itself, though the joined
    disc has a song of that number too; the joined disc's songs keep theirs."""
    album = _two_copies()
    album["tracks"].append({"disc_number": None, "track_number": 2, "title": "Night One (Bonus Track)", "artist": "Band",
                            "track_id": 120})
    evening = [f"Evening Air {number}" for number in range(1, 9)]
    album["tracks"] += [{"disc_number": None, "track_number": number, "title": title, "artist": "Band",
                         "track_id": 200 + number} for number, title in enumerate(evening, start=1)]
    album["joined_discs"] = [{"track_ids": list(range(201, 209)), "disc_title": "", "bonus_title": "Album CD2",
                              "main_title": "Album", "joined_under": "Album", "edition": None}]
    if matched:
        album["other_discs_local"] = True
        album["media"].append({"position": 2, "tracks": [
            {"position": number, "title": title, "artist_credit": [{"name": "Band"}]}
            for number, title in enumerate(evening, start=1)]})
        album["pairing_entries"] += [_entry(number, number, 200 + number, release_disc=2) for number in range(1, 9)]
    rows = compare_album(album)["rows"]
    assert [(row.get("local_track_id"), row["current_value"], row["proposed_value"], row["mode"]) for row in rows
            if row["field"] == "track_number"] == [(120, "2", "7", "auto")]
    # Songs 7 and 8 are alone at their places, so their rows name no track.
    assert [(row["track_number"], row.get("local_track_id")) for row in rows
            if row["field"] == "disc_number" and row["proposed_value"] == "2"] == (
        [*((number, 200 + number) for number in range(1, 7)), (7, None), (8, None)] if matched else [])


def test_of_two_files_paired_to_one_release_song_at_one_place_only_the_release_song_pairs():
    album = _album(["Opening", "Song 2"], ["Opening", "Song 2"], pairing=ORDER_EXACT)
    album["tracks"].append({**album["tracks"][0], "title": "night one", "track_id": 99})
    for track_id, track in zip((1, 2), album["tracks"]):
        track["track_id"] = track_id
    album["pairing_entries"] = [_entry(1, 1, 1), _entry(2, 2, 2), _entry(1, 1, 99)]
    assert [row for row in compare_album(album)["rows"] if row["field"] == "title"] == []


RENAME = {"from": "LMN", "to": "Lund Moor Nash"}


def _renamed(album):
    album["artist_name"] = "LMN"
    for track in album["tracks"]:
        track["artist"] = "LMN"
    return {**album, "artist_rename": RENAME}


def test_a_confirmed_artist_rename_is_one_waiting_row_on_each_album_of_the_artist():
    album = _renamed(_album(["Song 1", "Song 2"], ["Song 1", "Song 2"], pairing=ORDER_EXACT))
    album["release_credit"] = "Lund Moor Nash"
    for medium in album["media"]:
        for track in medium["tracks"]:
            track["artist_credit"] = [{"name": "Lund Moor Nash"}]
    album["tracks"].append({"disc_number": 1, "track_number": 3, "title": "Guest Song", "artist": "LMN & Fen Ash"})
    rows = [row for row in compare_album(album)["rows"] if row["field"] in ("album_artist", "artist")]
    # The rename holds the album's own artist rows: its album artist, and each track still under the old name, at
    # its place. A track credited with someone else keeps its own row.
    renamed = [(row["field"], row["disc_number"], row["track_number"], row["current_value"], row["proposed_value"],
                row["mode"]) for row in rows if row["kind"] == "artist_rename"]
    assert renamed == [("album_artist", 0, 0, "LMN", "Lund Moor Nash", "review"),
                       ("artist", 1, 1, "LMN", "Lund Moor Nash", "review"),
                       ("artist", 1, 2, "LMN", "Lund Moor Nash", "review")]


def test_an_undecided_album_of_a_renamed_artist_holds_the_rename_row_alone():
    album = _renamed({"title": "Album", "tracks": [{"disc_number": 1, "track_number": 1, "title": "x", "artist": "LMN"}]})
    assert [(row["field"], row["kind"]) for row in compare_album(album)["rows"]] == [
        ("album_artist", "artist_rename"), ("artist", "artist_rename")]


def test_an_album_no_longer_under_the_renamed_name_has_no_rename_row():
    album = {**_album(["Song 1"], ["Song 1"], pairing=ORDER_EXACT), "artist_rename": RENAME}
    assert [row for row in compare_album(album)["rows"] if row["kind"] == "artist_rename"] == []


def _box_disc(title):
    """A local album that is the fourth disc of a box whose discs each have their own name."""
    album = {**_album(["Storm Waltz", "Harbor Lights"], [], pairing=ORDER_EXACT, disc_position=4,
                      title=title, release_title="Sea Shanty Treasures Collection")}
    album["media"] = [{"position": position, "title": name, "tracks": [
        {"position": index, "title": song, "artist_credit": [{"name": "Band"}]}
        for index, song in enumerate(songs, start=1)]}
        for position, name, songs in ((1, "First Voyage", ["Sail Out"]), (2, "Second Voyage", ["Cast Off"]),
                                      (3, "Third Voyage", ["Anchor"]), (4, "Swashbuckler Suites",
                                                                        ["Storm Waltz", "Harbor Lights"]))]
    return album


def test_an_album_that_is_a_named_disc_of_a_box_is_proposed_that_discs_name():
    # The local album holds one disc of a collection: its name is the disc's own name, not the box's.
    rows = [row for row in _rows(_box_disc("Pirate Dances")) if row[0] == "album"]
    assert rows == [("album", 0, "Swashbuckler Suites", "album_title", "review")]
    # Already named as its disc: nothing, and never the box's name.
    assert [row for row in _rows(_box_disc("Swashbuckler Suites")) if row[0] == "album"] == []
    # Named as the box: that title stays, and the disc's name is the disc's alone.
    assert [row for row in _rows(_box_disc("Sea Shanty Treasures Collection")) if row[0] == "album"] == []


def _in_another_albums_folder(pairing=ORDER_EXACT):
    """Three release songs held in order; the second's file sits in another album's folder."""
    songs = ["Lantern Song", "Quay at Dusk", "Harbor Field"]
    album = _album(songs, songs, pairing=pairing)
    album["tracks"][1].update(foreign_folder=True, other_albums_folder=True)
    return album


def test_a_track_in_another_albums_folder_is_proposed_its_releases_own_folder_and_always_waits():
    rows = [row for row in compare_album(_in_another_albums_folder())["rows"] if row["field"] == "folder"]
    assert [(row["disc_number"], row["track_number"], row["current_value"], row["proposed_value"], row["kind"],
             row["mode"]) for row in rows] == [(1, 2, "shared", "1:2", "release_folder", "review")]
    assert "release_folder" not in AUTO_KINDS


def test_a_track_in_its_own_folder_or_not_paired_is_never_proposed_a_folder():
    assert not [row for row in compare_album(_album(["A", "B"], ["A", "B"], pairing=ORDER_EXACT))["rows"]
                if row["field"] == "folder"]
    album = _in_another_albums_folder({"match_quality": "ambiguous", "pairing": {}})
    assert not [row for row in compare_album(album)["rows"] if row["field"] == "folder"]


def test_a_folder_move_the_user_removed_from_the_queue_is_not_proposed_again():
    album = _in_another_albums_folder()
    album["exceptions"] = {("folder", 1, 2, "shared", "1:2"): "removed_correction"}
    assert not [row for row in compare_album(album)["rows"] if row["field"] == "folder"]


def test_a_track_is_in_another_albums_folder_where_that_folders_other_files_outnumber_the_albums_own():
    # The folder's stored audio count against the album's own files there: a found track among another album's
    # ten files is in its folder; an album holding most of a folder, or every file of it, is in its own; a folder
    # never counted (no stored count) is never guessed.
    def track(folder, count):
        return {"folder_key": folder, "folder_audio_files": count}

    tracks = [track("x:/shared/harbor", 11), track("x:/own/cedar", 3), track("x:/own/cedar", 3),
              track("x:/half/a", 2), track("x:/uncounted", None), track(None, None)]
    mark_foreign_folders(tracks)
    assert [bool(entry.get("foreign_folder")) for entry in tracks] == [True, False, False, False, False, False]


@pytest.mark.parametrize(("folder", "audio", "owner", "leaves"), [
    ("X:/Music/Ferrymen", 10, {"files": 8, "same_release": False, "title": "Ferry Songs"}, True),
    # The folder is named after the album, or after its release; "CD2" inside it says no album.
    ("X:/Music/1984 - Quiet Harbour & Rare Songs", 10, {"files": 8, "same_release": False, "title": "Ferry Songs"}, False),
    ("X:/Music/1984 - Harbour Nights [2001]", 10, {"files": 8, "same_release": False, "title": "Ferry Songs"}, False),
    ("X:/Music/Quiet Harbour/CD2", 10, {"files": 8, "same_release": False, "title": "Ferry Songs"}, False),
    ("X:/Music/Ferrymen/CD2", 10, {"files": 8, "same_release": False, "title": "Ferry Songs"}, True),
    # Another disc or edition of its release is there; many albums' songs are there; nothing is known of them.
    ("X:/Music/Ferrymen", 10, {"files": 8, "same_release": True, "title": "Ferry Songs"}, False),
    ("X:/Music/The Lamplighters", 40, {"files": 12, "same_release": False, "title": "Ferry Songs"}, False),
    ("X:/Music/Ferrymen", 10, None, False),
])
def test_a_song_leaves_a_shared_folder_only_where_it_is_another_albums(folder, audio, owner, leaves):
    track = {"folder": folder, "folder_key": folder.casefold()}
    mark_other_albums_folders([track], [{"folder_key": folder.casefold(), "audio": audio, "files": 2, "owner": owner}],
                              ["Harbour Nights (Deluxe Edition)", None], title="Quiet Harbour (Live at the Mill)")
    assert track["other_albums_folder"] is leaves


@pytest.mark.parametrize(("title", "owner", "folder", "leaves"), [
    # Two discs of one deluxe edition in one folder, matched to different releases, under any folder name.
    ("Tidewater (Deluxe Edition) (Live At Marrow, 23/11/1973) - Disc 2", "Tidewater (Deluxe Edition) - Disc 1",
     "X:/Music/Set", False),
    ("Lamps Out Early CD2", "Lamps Out Early", "X:/Music/Set", False),
    ("Lamps Out Early", "Lamps Out Early CD2", "X:/Music/Set", False),
    # Titled as a disc alone: a disc of the album it lies with.
    ("CD 2 - Live at Marrow", "Lamps Out Early", "X:/Music/Set", False),
    # The folder names the album right after the year, words joined by "_".
    ("Tidewater", "Ferry Songs", "X:/Music/1973Tidewater(Deluxe_Edition)", False),
    # Another album, also one whose name only begins alike or holds a number.
    ("Tidewater", "Ferry Songs", "X:/Music/Set", True),
    ("Tidewater", "Tidewater Nights", "X:/Music/Set", True),
    ("Tidewater 2", "Tidewater", "X:/Music/Set", True),
])
def test_a_disc_in_the_folder_of_its_albums_other_disc_never_leaves_it(title, owner, folder, leaves):
    track = {"folder": folder, "folder_key": folder.casefold()}
    mark_other_albums_folders([track], [{"folder_key": folder.casefold(), "audio": 27, "files": 12, "owner": {
        "files": 15, "same_release": False, "title": owner}}], [title], title=title)
    assert track["other_albums_folder"] is leaves


def test_a_renamed_track_sharing_its_place_with_a_guests_track_names_its_own():
    album = _renamed(_album(["Song 1"], ["Song 1"], pairing=ORDER_EXACT))
    album["tracks"][0]["track_id"] = 11
    album["tracks"].append({"disc_number": 1, "track_number": 1, "title": "Coda", "artist": "Guest Singer",
                            "track_id": 12})
    rows = [row for row in compare_album(album)["rows"] if row["kind"] == "artist_rename" and row["field"] == "artist"]
    assert [(row["track_number"], row.get("local_track_id")) for row in rows] == [(1, 11)]


from music_app.services.musicbrainz_correction_kinds import album_folder_rows  # noqa: E402


def _spread(outside_root="main_library", home_root="main_library", outside="X:/Inbox/Northern Tales (extra)",
            home="X:/Music/Northern Tales"):
    """Northern Tales: tracks 1-3 in its own folder, 4-5 in a folder outside it."""
    def track(track_id, number, folder, root):
        return {"track_id": track_id, "disc_number": 1, "track_number": number, "title": f"Song {number}",
                "folder": folder, "root_kind": root}
    return ([track(10 + n, n, home, home_root) for n in (1, 2, 3)]
            + [track(10 + n, n, outside, outside_root) for n in (4, 5)])


def test_an_albums_files_in_a_folder_outside_its_own_are_one_row_moving_them_into_it():
    [row] = album_folder_rows(_spread(), source="musicbrainz", exceptions={})
    assert {key: row[key] for key in ("field", "disc_number", "track_number", "current_value", "proposed_value",
                                      "kind", "mode", "local_track_id")} == {
        "field": "folder", "disc_number": 0, "track_number": 0, "current_value": "Northern Tales (extra)",
        "proposed_value": "Northern Tales", "kind": "album_folder", "mode": "review", "local_track_id": 14}


def test_files_waiting_in_a_secondary_root_move_into_the_main_library_album_folder_on_their_own():
    [row] = album_folder_rows(_spread(outside_root="new_arrivals"), source="musicbrainz", exceptions={})
    assert row["mode"] == "auto"
    for outside_root, home_root in (("main_library", "new_arrivals"), ("hoard", "new_arrivals"),
                                    ("main_library", "main_library")):
        [row] = album_folder_rows(_spread(outside_root, home_root), source="musicbrainz", exceptions={})
        assert row["mode"] == "review", (outside_root, home_root)


def test_disc_folders_of_one_album_folder_are_never_outside_it():
    tracks = _spread(outside="X:/Music/Northern Tales/CD2")
    assert album_folder_rows(tracks, source="musicbrainz", exceptions={}) == []
    tracks = _spread(outside="X:/Music/Northern Tales CD2", home="X:/Music/Northern Tales CD1")
    assert album_folder_rows(tracks, source="musicbrainz", exceptions={}) == []


def test_no_move_is_proposed_that_would_put_two_songs_at_one_place():
    """Whatever the folders are called, and wherever they are: the song numbers of both start at 1."""
    tracks = [{**track, "track_number": track["track_number"] - 3, "title": f"Other {track['track_number']}"}
              if track["track_number"] > 3 else track for track in _spread()]
    tracks[-1]["title"] = "Song 3"  # One song on both keeps the two folders one album.
    assert album_folder_rows(tracks, source="musicbrainz", exceptions={}) == []
    # Nor beside a song of another title, or one whose number is not known.
    for number in (3, 0):
        tracks = [{**track, "track_number": number} if track["track_id"] == 15 else track for track in _spread()]
        assert album_folder_rows(tracks, source="musicbrainz", exceptions={}) == []
    # Of two outside folders that fit the album folder but not each other, only the first is proposed.
    second = [{**_spread()[3], "track_id": 40 + number, "track_number": number, "title": title,
               "folder": "X:/Later/Northern Tales (more)"} for number, title in ((4, "Else 4"), (9, "Song 4"))]
    assert [row["current_value"] for row in album_folder_rows(_spread() + second, source="musicbrainz", exceptions={})] == [
        "Northern Tales (extra)"]


@pytest.mark.parametrize("extra", [0, 2])
@pytest.mark.parametrize("root", ["main_library", "new_arrivals"])
def test_a_folder_of_copies_is_never_proposed_also_with_songs_of_its_own(root, extra):
    """Duplicate files' own rule: a song both folders hold on one disc, whatever its number or spelling."""
    home = _spread()[:3]
    copies = [{**track, "track_id": 30 + track["track_id"], "track_number": track["track_number"] + 10,
               "title": track["title"].upper() + "!", "folder": "X:/Inbox/Northern Tales [FLAC]", "root_kind": root}
              for track in home[:2]]
    more = [{**copies[0], "track_id": 60 + n, "track_number": 20 + n, "title": f"Extra {n}"} for n in range(extra)]
    assert album_folder_rows(home + copies + more, source="musicbrainz", exceptions={}) == []


def test_another_disc_under_another_parent_is_never_moved_into_the_first_discs_folder():
    tracks = [{**track, "disc_number": 2} if track["track_number"] > 3 else track for track in _spread()]
    assert album_folder_rows(tracks, source="musicbrainz", exceptions={}) == []


def test_one_albums_songs_spread_over_folders_named_after_its_guests_are_each_proposed():
    tracks = [{**track, "folder": folder} for track, folder in zip(_spread(), (
        *("X:/Music/Northern Tales",) * 3, "X:/Music/Northern Tales (feat. Ada Reed)", "X:/Music/Northern Tales (feat. Tom Vale)"))]
    assert [(row["current_value"], row["proposed_value"], row["mode"])
            for row in album_folder_rows(tracks, source="musicbrainz", exceptions={})] == [
        ("Northern Tales (feat. Ada Reed)", "Northern Tales", "review"),
        ("Northern Tales (feat. Tom Vale)", "Northern Tales", "review")]


def test_two_discs_side_by_side_outside_the_album_folder_are_not_moved_as_one():
    discs = [{**track, "folder": f"X:/Inbox/Northern Tales CD{track['track_number'] - 3}"}
             if track["track_number"] > 3 else track for track in _spread()]
    assert album_folder_rows(discs, source="musicbrainz", exceptions={}) == []


def test_one_folder_a_found_track_or_a_move_the_user_removed_makes_no_row():
    one = [track for track in _spread() if track["track_number"] <= 3]
    assert album_folder_rows(one, source="musicbrainz", exceptions={}) == []
    found = [{**track, "foreign_folder": track["track_number"] > 3} for track in _spread()]
    assert album_folder_rows(found, source="musicbrainz", exceptions={}) == [], "the found track's own row moves it"
    removed = {("folder", 0, 0, "Northern Tales (extra)", "Northern Tales"): "removed"}
    assert album_folder_rows(_spread(), source="musicbrainz", exceptions=removed) == []


def test_a_compared_album_in_two_folders_lists_its_outside_folders_move():
    album = _album(["Song 1", "Song 2"], ["Song 1", "Song 2"], pairing=ORDER_EXACT)
    for track, folder in zip(album["tracks"], ("X:/Music/Ember", "X:/Inbox/Ember extra")):
        track.update({"track_id": track["track_number"], "folder": folder, "root_kind": "main_library"})
    album["tracks"].append({**album["tracks"][0], "track_id": 3, "track_number": 3, "title": "Song 3"})
    rows = [row for row in compare_album(album)["rows"] if row["kind"] == "album_folder"]
    assert [(row["current_value"], row["proposed_value"], row["mode"]) for row in rows] == [
        ("Ember extra", "Ember", "review")]


def test_a_renamed_track_with_a_guests_copy_title_at_its_place_still_names_its_own():
    # Same place, same title: no copy of one song when only one of them is under the old name.
    album = _renamed(_album(["Coda"], ["Coda"], pairing=ORDER_EXACT))
    album["tracks"][0]["track_id"] = 11
    album["tracks"].append({"disc_number": 1, "track_number": 1, "title": "Coda", "artist": "Guest Singer",
                            "track_id": 12})
    rows = [row for row in compare_album(album)["rows"] if row["kind"] == "artist_rename" and row["field"] == "artist"]
    assert [(row["track_number"], row.get("local_track_id")) for row in rows] == [(1, 11)]


def test_of_two_folders_holding_as_many_tracks_the_main_library_one_is_the_albums_own():
    # One track in the main-library album folder, one in New Arrivals: path order would make New Arrivals home.
    tracks = [{"track_id": 21, "disc_number": 1, "track_number": 1, "title": "Song 1", "folder": "X:/Music/Northern Tales",
               "root_kind": "main_library"},
              {"track_id": 22, "disc_number": 1, "track_number": 2, "title": "Song 2",
               "folder": "X:/Inbox/Northern Tales (extra)", "root_kind": "new_arrivals"}]
    for ordered in (tracks, tracks[::-1]):
        [row] = album_folder_rows(ordered, source="musicbrainz", exceptions={})
        assert (row["current_value"], row["proposed_value"], row["mode"], row["local_track_id"]) == (
            "Northern Tales (extra)", "Northern Tales", "auto", 22)


def test_copies_of_one_song_at_one_place_spelled_differently_each_take_the_correction():
    album = _album(["Harbor Lights", "Song 2"], ["Harbour Lights", "Song 2"], pairing=ORDER_EXACT)
    album["tracks"].append({**album["tracks"][0], "title": "Harbor  Light"})
    for track_id, track in zip((1, 2, 99), album["tracks"]):
        track["track_id"] = track_id
    album["pairing_entries"] = [_entry(1, 1, 1), _entry(2, 2, 2), _entry(1, 1, 99)]
    assert [(row["current_value"], row["proposed_value"], row["local_track_id"])
            for row in compare_album(album)["rows"] if row["field"] == "title"] == [
        ("Harbor Lights", "Harbour Lights", 1), ("Harbor  Light", "Harbour Lights", 99)]


def _edited(title, release="Quiet Harbour", *, certain=True, group=(), **extra):
    """The album-title and edition rows of an album titled ``title``, matched to ``release``."""
    album = _album(["Amber", "Cedar"], ["Amber", "Cedar"], pairing=ORDER_EXACT, certain_match=certain,
                   title=title, release_title=release, release_group_title="Quiet Harbour",
                   group_releases=[{"title": name} for name in group]) | extra
    return [(row["field"], row["current_value"], row["proposed_value"], row["mode"])
            for row in compare_album(album)["rows"] if row["field"] in ("album", "edition")]


def _moved(title, edition, plain="Quiet Harbour", *, held="", mode="auto"):
    return [("album", title, plain, mode), ("edition", held, edition, mode)]


@pytest.mark.parametrize("title, edition", [
    ("Quiet Harbour (Deluxe Edition)", "Deluxe Edition"), ("Quiet Harbour [2011 Remaster]", "2011 Remaster"),
    ("Quiet Harbour (20th Anniversary Edition Remix)", "20th Anniversary Edition Remix"),
    ("Quiet Harbour - Limited Edition", "Limited Edition"), ("Quiet Harbour 30th Anniversary Edition", "30th Anniversary Edition"),
])
def test_an_edition_in_an_albums_title_moves_to_its_edition_tag(title, edition):
    assert _edited(title) == _moved(title, edition)
    assert _edited(title, title) == _moved(title, edition), "whatever the release's own title says"
    assert _edited(title, group=[title]) == _moved(title, edition), "a title of the release group is no reason to keep it"
    assert _edited(title, certain=False) == _moved(title, edition, mode="review")


def test_the_rest_of_the_title_is_corrected_with_it():
    assert _edited("quiet harbor (Deluxe Edition)") == _moved("quiet harbor (Deluxe Edition)", "Deluxe Edition")
    assert _edited("Quiet Harbour (Live, 2011 Remaster)") == _moved(
        "Quiet Harbour (Live, 2011 Remaster)", "2011 Remaster", "Quiet Harbour (Live)")
    assert _edited("Quiet Harbour, Part 2 (Deluxe)") == _moved(
        "Quiet Harbour, Part 2 (Deluxe)", "Deluxe", "Quiet Harbour, Part 2")


@pytest.mark.parametrize("title", ["Quiet Harbour (Live)", "Quiet Harbour (Remix)", "Quiet Harbour (Demo)",
                                   "Quiet Harbour (Acoustic)", "Quiet Harbour, Part 2"])
def test_a_version_or_a_part_is_no_edition(title):
    assert _edited(title) == []


def test_an_edition_tag_is_added_to_and_one_that_says_it_stays():
    title = "Quiet Harbour (Deluxe Edition)"
    assert _edited(title, edition="2011 Remaster") == _moved(title, "2011 Remaster, Deluxe Edition", held="2011 Remaster")
    assert _edited(title, edition="deluxe edition") == [("album", title, "Quiet Harbour", "auto")]


def test_a_releases_edition_never_enters_the_title_and_fills_an_empty_tag():
    assert _edited("Quiet Harbour", "Quiet Harbour (Deluxe Edition)") == [("edition", "", "Deluxe Edition", "auto")]
    assert _edited("Quiet Harbour", "Quiet Harbour (Deluxe Edition)", edition="2011 Remaster") == []


def test_a_title_and_its_edition_are_one_change():
    title = "Quiet Harbour (Deluxe Edition)"
    dropped, moved = ("album", 0, 0, title, "Quiet Harbour"), ("edition", 0, 0, "", "Deluxe Edition")
    for change in (dropped, moved):
        assert _edited(title, exceptions={change: "removed"}) == _moved(title, "Deluxe Edition", mode="review")
    assert _edited(title, exceptions={moved: "confirmed_edit"}) == [], "the user's own edition tag stays, whole"


def test_an_album_title_typed_and_kept_against_the_match_is_suggested_and_never_applied_by_itself():
    title = "Quiet Harbour (Deluxe Edition)"
    kept = {("album", 0, 0, title, "Quiet Harbour"): "confirmed_edit"}
    assert _edited(title, exceptions=kept) == _moved(title, "Deluxe Edition", mode="review")
    # Whatever the match offered when the title was kept, and a change of capitals alone too.
    assert _edited("quiet harbour") == [("album", "quiet harbour", "Quiet Harbour", "auto")]
    assert _edited("quiet harbour", exceptions={("album", 0, 0, "quiet harbour", "An Older Offer"): "confirmed_edit"}) \
        == [("album", "quiet harbour", "Quiet Harbour", "review")]
    album = _album(["Amber", "Cedar"], ["Amber", "Cedar"], pairing=ORDER_EXACT, certain_match=True,
                   title="quiet harbour", release_title="Quiet Harbour", release_group_title="Quiet Harbour",
                   exceptions={("album", 0, 0, "quiet harbour", "Quiet Harbour"): "confirmed_edit"})
    [row] = [row for row in compare_album(album)["rows"] if row["field"] == "album"]
    assert row["after_undo"] is True and not row.get("pair_proven"), "the typed title stays the one shown"
    # Another title than the kept one is an ordinary suggestion again.
    assert _edited("quiet harbour", exceptions={("album", 0, 0, "Another Name", "Quiet Harbour"): "confirmed_edit"}) \
        == [("album", "quiet harbour", "Quiet Harbour", "auto")]


def test_a_cue_sheets_album_loses_the_edition_from_its_shown_title_only():
    title = "Quiet Harbour (Deluxe Edition)"
    tracks = [{"disc_number": 1, "track_number": number, "title": name, "artist": "Band", "cue": True}
              for number, name in enumerate(("Amber", "Cedar"), 1)]
    assert _edited(title, tracks=tracks) == _moved(title, "Deluxe Edition")

    def shown_only(**extra):
        album = _album(["Amber", "Cedar"], ["Amber", "Cedar"], pairing=ORDER_EXACT, certain_match=True, title=title,
                       release_title="Quiet Harbour", release_group_title="Quiet Harbour", artist_name="Someone") | extra
        return {row["field"]: row.get("shown_only", False) for row in compare_album(album)["rows"]
                if row["field"] in ("album", "edition", "album_artist")}
    assert {field: only for field, only in shown_only(tracks=tracks).items() if field != "album_artist"} == {
        "album": True, "edition": True}
    assert shown_only(tracks=tracks).get("album_artist", False) is False
    assert not any(shown_only().values())
    assert shown_only(tracks=tracks, edition="Deluxe")["album"] is True, "the sheet keeps its title with the tag there too"
    assert shown_only(tracks=tracks, title="Quiet Harbor").get("album") is False, "another correction is still written"


def test_an_album_played_through_a_cue_sheet_shows_its_title_spelled_right_and_writes_nothing():
    # The sheet is not rewritten, yet the app shows the release's spelling, the edition in its own field.
    album = _album(["Amber", "Cedar"], ["Amber", "Cedar"], pairing=ORDER_EXACT, certain_match=True,
                   title="Quiet Harbor (Deluxe Edition)", release_title="Quiet Harbour",
                   release_group_title="Quiet Harbour")
    for track in album["tracks"]:
        track["cue"] = True
    rows = {row["field"]: row for row in compare_album(album)["rows"]}
    assert (rows["album"]["proposed_value"], rows["album"]["mode"]) == ("Quiet Harbour", "auto")
    assert rows["edition"]["proposed_value"] == "Deluxe Edition"
    assert rows["album"]["shown_only"] and rows["edition"]["shown_only"]


def test_any_source_moves_an_edition_through_the_same_row():
    from music_app.services.musicbrainz_correction_kinds import edition_rows

    title = {"field": "album", "kept": False}
    row = edition_rows([title], title="Quiet Harbour (Deluxe Edition)", proposed="Quiet Harbour", edition="2011 Remaster",
                       source="discogs")[1]
    assert (row["field"], row["current_value"], row["proposed_value"], row["source"]) == (
        "edition", "2011 Remaster", "2011 Remaster, Deluxe Edition", "discogs")
    assert [row["proposed_value"] for row in edition_rows(
        [], title="Quiet Harbour", proposed="Quiet Harbour (Deluxe)", edition=None, source="discogs")] == ["Deluxe"]
    assert _edited("Quiet Harbour (Deluxe Edition)", source="discogs") == _moved(
        "Quiet Harbour (Deluxe Edition)", "Deluxe Edition"), "a Discogs album is compared the same way"


def _named_by_its_folder(count, **extra):
    """An album whose songs have no tags: what it is shown by comes from its folder's and files' names."""
    titles = ["Copper Tide", "Lantern Street", "Salt and Timber", "Northern Ferry"][:count]
    album = _perfect(_album(titles, titles, pairing=ORDER_EXACT, **extra))
    names = {"album": "Harbour", "album_artist": "Amberline", "artist": "Amberline", "title": "", "track_number": 1}
    for track in album["tracks"]:
        track["from_names"] = names
    return album


def test_an_album_named_by_its_folder_is_compared_by_the_empty_tags_of_its_files():
    album = _named_by_its_folder(3)
    rows = compare_album(album)["rows"]
    assert {row["current_value"] for row in rows} == {""}, "the shown names are no tags"
    assert {(row["field"], row["track_number"]) for row in rows} >= {
        ("album", 0), ("album_artist", 0), *((field, place) for field in ("title", "artist", "track_number")
                                             for place in (1, 2, 3))}
    assert {row["mode"] for row in rows} == {"auto"}, "a certain release fills empty tags by itself"

    for track in album["tracks"]:
        del track["from_names"]
    assert not {row["field"] for row in compare_album(album)["rows"]} & {"title", "track_number"}


def test_one_tagged_song_makes_the_albums_own_tags_real_ones():
    album = _named_by_its_folder(3)
    del album["tracks"][0]["from_names"]
    rows = compare_album(album)["rows"]
    assert not [row for row in rows if row["field"] in ("album", "album_artist") and row["current_value"] == ""]
    assert {row["track_number"] for row in rows if row["field"] == "title"} == {2, 3}


@pytest.mark.parametrize("tagged,seconds,kind,mode", [
    ("Various", 184, "placeholder", "auto"), ("Various Artists", 184, "placeholder", "auto"),
    ("VA", 184, "placeholder", "auto"), ("Soundtrack", 184, "placeholder", "auto"),
    ("Morgan Placeholder", 184, "track_artist_renamed", "review"),  # a name of somebody is no placeholder
    ("Various", 260, "track_artist_renamed", "review"),  # nor is another recording's artist this song's
])
def test_a_song_tagged_as_nobody_takes_the_artists_of_the_track_it_pairs_with(tagged, seconds, kind, mode):
    """Its title written another way ("$20 Waltz") changes nothing: the release is certain and the pair with it."""
    titles = ["Sail Out", "Harbour Song", "Last Light", "Paper Coat"]
    album = _perfect(_album([*titles, "$20 Waltz"], [*titles, "Twenty Dollar Waltz"], pairing=ORDER_EXACT,
                            release_credit="Various Artists", certain_match=True), 180)
    solo, listed = album["tracks"][-1], album["media"][0]["tracks"][-1]
    solo["artist"], listed["length"] = tagged, seconds * 1000
    listed["artist_credit"] = [{"name": "Robin Example", "join_phrase": " & "}, {"name": "Casey Sample"}]

    assert [row for row in _rows(album) if row[0] == "artist"] == [("artist", 5, "Robin Example & Casey Sample", kind, mode)]


from music_app.services.musicbrainz_correction_kinds import disc_folder_place, disc_folder_rows  # noqa: E402


def _joined(first="X:/Music/Glass Harbour", second="X:/Inbox/Harbour Nights", *, disc=2, tagged=1, year=2002,
            title="Glass Harbour", joined=True):
    """Glass Harbour: songs 11-13 its own, songs 21-22 a disc joined from an album of its own, still tagged disc 1."""
    def track(track_id, number, folder, disc_number):
        return {"track_id": track_id, "disc_number": disc_number, "track_number": number, "title": f"Song {track_id}",
                "folder": folder, "root_kind": "main_library"}
    return {"title": title, "year": year,
            "tracks": [track(10 + n, n, first, 1) for n in (1, 2, 3)] + [track(20 + n, n, second, tagged) for n in (1, 2)],
            "joined_discs": [{"track_ids": [21, 22], "disc": disc}] if joined else []}


def _disc_rows(album, exceptions=None):
    return [(row["current_value"], row["proposed_value"], row["kind"], row["mode"], row["local_track_id"])
            for row in disc_folder_rows(album, source="musicbrainz", exceptions=exceptions or {})]


def test_joined_discs_in_unrelated_folders_are_each_proposed_their_disc_folder_under_one_album_folder():
    assert _disc_rows(_joined()) == [
        ("Glass Harbour", "2002 - Glass Harbour/CD1", "album_folder", "review", 11),
        ("Harbour Nights", "2002 - Glass Harbour/CD2", "album_folder", "review", 21)]
    # The disc is the join's, whatever the files' tags say; an album without a year is named alone.
    assert [row[1] for row in _disc_rows(_joined(disc=3, tagged=None, year=None))] == [
        "Glass Harbour/CD1", "Glass Harbour/CD3"]
    # Side by side in one folder that is not their album's: proposed too.
    assert len(_disc_rows(_joined("X:/Music/Glass Harbour", "X:/Music/Harbour Nights"))) == 2


def test_a_folder_name_cannot_hold_what_a_title_may():
    [first, _second] = _disc_rows(_joined(title='Glass: Harbour / "Live"?'))
    assert first[1] == "2002 - Glass Harbour Live/CD1"


def test_discs_already_under_one_album_folder_are_proposed_nothing():
    assert _disc_rows(_joined("X:/Music/Glass Harbour/CD1", "X:/Music/Glass Harbour/CD2")) == []
    assert _disc_rows(_joined("X:/Music/Old Name/Disc 1", "X:/Music/Old Name/Disc 2")) == []
    # One disc in its place and one not: only the one that is not.
    assert _disc_rows(_joined("X:/Music/2002 - Glass Harbour/CD1", "X:/Inbox/Harbour Nights")) == [
        ("Harbour Nights", "2002 - Glass Harbour/CD2", "album_folder", "review", 21)]


def test_an_album_without_a_joined_disc_or_not_plainly_one_folder_a_disc_is_proposed_no_disc_folder():
    assert _disc_rows(_joined(joined=False)) == []
    assert _disc_rows(_joined(disc=None)) == [], "Loose bonus songs are no disc."
    assert _disc_rows(_joined(disc=1)) == [], "The joined disc's number is the album's own."
    assert _disc_rows(_joined("X:/Music/Glass Harbour", "X:/Music/Glass Harbour")) == [], "Two discs in one folder."
    scattered = _joined()
    scattered["tracks"][1]["folder"] = "X:/Music/Elsewhere"
    assert _disc_rows(scattered) == [], "The album's own songs are in two folders."
    two_discs = _joined()
    two_discs["tracks"][2]["disc_number"] = 2
    assert _disc_rows(two_discs) == [], "The album's own songs are on two discs."


def test_a_disc_folder_move_the_user_removed_from_the_queue_is_not_proposed_again():
    kept = {("folder", 0, 0, "Harbour Nights", "2002 - Glass Harbour/CD2"): "removed"}
    assert [row[0] for row in _disc_rows(_joined(), kept)] == ["Glass Harbour"]


def test_a_folder_row_names_its_disc_folder_place_only_when_it_moves_a_joined_disc():
    [first, second] = disc_folder_rows(_joined(), source="musicbrainz", exceptions={})
    assert (disc_folder_place(first), disc_folder_place(second)) == (("2002 - Glass Harbour", 1), ("2002 - Glass Harbour", 2))
    [outside] = album_folder_rows(_spread(), source="musicbrainz", exceptions={})
    assert disc_folder_place(outside) is None
    assert disc_folder_place({**first, "kind": "release_folder"}) is None


@pytest.mark.parametrize("shown", ["Glass Harbour", "Glass Harbour (CD 1)"])
def test_disc_folders_are_named_after_the_title_the_app_shows(shown):
    title = "Glass Harbour (CD 1)"
    album = _album(["Sail Out", "Low Tide"], ["Sail Out", "Low Tide"], pairing=ORDER_EXACT, certain_match=True,
                   title=title, release_title="Glass Harbour", release_group_title="Glass Harbour", year=2002,
                   shown_title=shown, joined_discs=[{"track_ids": [31], "disc": 2}])
    for track, track_id in zip(album["tracks"], (11, 12)):
        track.update(track_id=track_id, folder="X:/Music/Glass Harbour (CD 1)", root_kind="main_library")
    album["tracks"].append({"track_id": 31, "disc_number": None, "track_number": 1, "title": "Evening One",
                            "artist": "Band", "folder": "X:/Music/Glass Harbour (CD 2)", "root_kind": "main_library"})

    rows = compare_album(album)["rows"]

    assert [row["proposed_value"] for row in rows if row["field"] == "folder"] == [
        f"2002 - {shown}/CD1", f"2002 - {shown}/CD2"]


def test_a_disc_folder_row_the_user_removed_stays_away_when_the_album_has_another_title():
    removed = {("folder", 0, 0, "Glass Harbour", "2002 - Glass Harbour (CD 1)/CD1"): "removed_correction"}
    assert [row[0] for row in _disc_rows(_joined(), removed)] == ["Harbour Nights"]


@pytest.mark.parametrize("decision", ["approved", "undone"])
def test_an_answer_on_a_disc_folder_stays_when_the_album_has_another_title(decision):
    from music_app.services.musicbrainz_decision_places import follow_disc_folders, wait_after_undo

    rows = disc_folder_rows(_joined(), source="musicbrainz", exceptions={})
    answer = {"album_key": "glass", "field": "folder", "disc_number": 0, "track_number": 0,
              "current_value": "Harbour Nights", "proposed_value": "2002 - Glass Harbour (CD 1)/CD2",
              "decision": decision, "local_track_id": None}

    [now], [moved] = follow_disc_folders([answer], rows)

    assert now["proposed_value"] == moved["to_proposed"] == "2002 - Glass Harbour/CD2"
    assert moved["proposed_value"] == "2002 - Glass Harbour (CD 1)/CD2", "found where it is stored"
    wait_after_undo(rows, [now])
    assert not any(row.get("after_undo") for row in rows), "not asked again"
    assert follow_disc_folders([now], rows) == ([now], []), "once"


def test_a_joined_albums_corrections_are_proposed_beside_its_folder_rows_which_hold_none_of_them():
    album = _album(["Sail Out", "Low Tide"], ["Sail Out", "Low Tide"], pairing=ORDER_EXACT, year=2002, joined_discs=[
        {"track_ids": [31], "disc": 2, "disc_title": "Nine Nights After", "bonus_title": "Album (Bonus CD)",
         "main_title": "Album", "joined_under": "Album", "edition": None}])
    for track, track_id in zip(album["tracks"], (11, 12)):
        track.update(track_id=track_id, disc_number=None, folder="X:/Music/Band/Album", root_kind="main_library")
    album["tracks"].append({"track_id": 31, "disc_number": None, "track_number": 1, "title": "Evening One",
                            "artist": "Band", "folder": "X:/Inbox/Album (Bonus CD)", "root_kind": "main_library"})

    rows = compare_album(album)["rows"]

    # The joined disc is one album with its corrections whether or not its folder is ever moved.
    assert [(row["local_track_id"], row["proposed_value"]) for row in rows if row["field"] == "disc_subtitle"] == [
        (31, "Nine Nights After")]
    assert [(row["current_value"], row["proposed_value"], row["mode"], row["local_track_id"]) for row in rows
            if row["field"] == "folder"] == [("Album", "2002 - Album/CD1", "review", 11),
                                             ("Album (Bonus CD)", "2002 - Album/CD2", "review", 31)]
