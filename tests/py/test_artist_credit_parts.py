"""A credit that names the same artist twice is malformed source data (owner, 2026-12-15).

Every credit reader takes it collapsed: the repeat goes, with the join phrase that led to it. No
database; every name is invented.
"""
from __future__ import annotations

from music_app.services.artist_credit_parts import collapsed_credit, collapsed_release, repeats_artist
from music_app.services.musicbrainz_corrections_postgres import compare_stored_album
from music_app.services.musicbrainz_release_identity import credit_text

DUO = "00000000-0000-4000-8000-00000000d001"
GUEST = "00000000-0000-4000-8000-00000000d002"


def _part(name, mbid, join=""):
    return {"name": name, "artist_mbid": mbid, "artist_name": name, "join_phrase": join}


REPEATED = [_part("Fixture Duo", DUO, " > "), _part("Fixture Duo", DUO)]


def test_a_repeated_artist_collapses_into_its_first_part_without_the_join_that_led_to_the_repeat():
    assert collapsed_credit(REPEATED) == [_part("Fixture Duo", DUO)]
    assert credit_text(REPEATED) == "Fixture Duo"
    assert repeats_artist(REPEATED)


def test_any_join_phrase_and_any_place_of_the_repeat_collapses():
    credit = [_part("Fixture Duo", DUO, " & "), _part("Guest Singer", GUEST, " & "), _part("Fixture Duo", DUO.upper())]
    assert credit_text(credit) == "Fixture Duo & Guest Singer"
    feat = [_part("Fixture Duo", DUO, " / "), _part("Fixture Duo", DUO, " feat. "), _part("Guest Singer", GUEST)]
    assert credit_text(feat) == "Fixture Duo feat. Guest Singer"


def test_a_credit_naming_each_artist_once_is_read_as_written():
    joint = [_part("Fixture Duo", DUO, " & "), _part("Guest Singer", GUEST)]
    assert collapsed_credit(joint) == joint and not repeats_artist(joint)
    # Two parts of one name are two artists unless they are one artist.
    namesakes = [_part("Fixture Duo", DUO, " & "), _part("Fixture Duo", GUEST)]
    assert credit_text(namesakes) == "Fixture Duo & Fixture Duo" and not repeats_artist(namesakes)


def test_a_discogs_credit_repeating_one_artist_collapses_by_its_discogs_id():
    credit = [{"name": "Fixture Duo", "artist_name": "Fixture Duo", "join_phrase": " > ", "discogs_artist_id": 7},
              {"name": "Fixture Duo", "artist_name": "Fixture Duo", "join_phrase": "", "discogs_artist_id": 7}]
    assert credit_text(credit) == "Fixture Duo" and repeats_artist(credit)


def test_a_release_whose_track_credit_repeats_an_artist_is_malformed():
    release = collapsed_release([_part("Fixture Duo", DUO)],
                                [{"position": 1, "tracks": [{"position": 1, "title": "Song", "artist_credit": REPEATED}]}])
    assert release["credit_repeats_artist"]
    assert release["media"][0]["tracks"][0]["artist_credit"] == [_part("Fixture Duo", DUO)]


def _compared(tag, credit):
    return compare_stored_album({
        "title": "Album", "artist_name": tag, "release_title": "Album", "artist_credit": credit,
        "media": [{"position": 1, "tracks": [{"position": 1, "title": "Song", "artist_credit": credit}]}],
        "tracks": [{"disc_number": 1, "track_number": 1, "title": "Song", "artist": tag}]})


def test_a_repeated_credit_equal_to_the_tag_once_collapsed_proposes_nothing_and_is_flagged():
    compared = _compared("Fixture Duo", REPEATED)
    assert compared["rows"] == []
    assert compared["remote_update_reasons"] == ["credit_repeats_artist"]


def test_a_repeated_credit_is_proposed_collapsed_and_never_as_the_source_wrote_it():
    compared = _compared("Fixture Duo Band", REPEATED)
    assert {(row["field"], row["proposed_value"]) for row in compared["rows"]} == {
        ("album_artist", "Fixture Duo"), ("artist", "Fixture Duo")}
    assert compared["remote_update_reasons"] == ["credit_repeats_artist"]
    assert _compared("Fixture Duo", [_part("Fixture Duo", DUO)])["remote_update_reasons"] == []


def test_a_discogs_release_repeating_an_artist_is_read_collapsed_and_flagged():
    artists = [{"name": "Fixture Duo", "id": 7, "join": ">"}, {"name": "Fixture Duo", "id": 7}]
    compared = compare_stored_album({
        "title": "Album", "artist_name": "Fixture Duo", "discogs_release_id": 1, "discogs_title": "Album",
        "discogs_artists": artists, "discogs_tracks": [{"disc": 1, "title": "Song", "artists": artists}],
        "tracks": [{"disc_number": 1, "track_number": 1, "title": "Song", "artist": "Fixture Duo"}]})
    assert compared["rows"] == [] and compared["remote_update_reasons"] == ["credit_repeats_artist"]


def test_album_details_never_show_a_repeated_credit_and_its_one_artist_by_the_main_name_shows_nothing():
    from music_app.services.musicbrainz_correction_display import credited_artist_name

    assert credited_artist_name(REPEATED) is None
    assert credited_artist_name([{**_part("Fixture Duo", DUO, " > "), "artist_name": "Fixture Folk Band"},
                                 {**_part("Fixture Duo", DUO), "artist_name": "Fixture Folk Band"}]) == "Fixture Duo"


def test_a_musicbrainz_release_numbering_a_suites_parts_bare_flags_its_album_beside_a_repeated_artist():
    suite = [{"position": index, "title": f"Titania ({index})", "artist_credit": [_part("Fixture Duo", DUO)]}
             for index in (1, 2)]
    row = {"title": "Album", "artist_name": "Fixture Duo", "release_title": "Album",
           "artist_credit": [_part("Fixture Duo", DUO)], "media": [{"position": 1, "tracks": suite}],
           "tracks": [{"disc_number": 1, "track_number": index, "title": f"Titania ({index})", "artist": "Fixture Duo"}
                      for index in (1, 2)]}
    assert compare_stored_album(row)["remote_update_reasons"] == ["part_number_style"]
    # One flag row per reason (0415): a release with both problems is flagged for both.
    assert compare_stored_album({**row, "artist_credit": REPEATED})["remote_update_reasons"] == [
        "credit_repeats_artist", "part_number_style"]
