"""Edits that go against MusicBrainz: how big a difference is."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

CASES = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "musicbrainz" / "tag-warning-cases.json")
                   .read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("case", CASES, ids=lambda case: f"{case['field']}-{case['value']}-{case['musicbrainz']}")
def test_difference_level_and_whether_saving_asks_first(case):
    from music_app.services.musicbrainz_tag_warnings import asks_first, warning_level

    arguments = (case["field"], case["value"], case["musicbrainz"])
    assert (warning_level(*arguments), asks_first(*arguments)) == (case["level"], case["confirm"])


def _album(**extra):
    return {"title": "Resolvance", "artist_name": "The Vela Collective", "release_title": "Resolvance",
            "release_credit": "Vela", "media": [], "tracks": [], **extra}


CONFIRMED = {("album_artist", 0, 0, "The Vela Collective", "Vela"): "confirmed_edit"}


def test_data_correction_leaves_a_confirmed_value_out():
    from music_app.services.musicbrainz_correction_kinds import compare_album

    assert compare_album(_album(exceptions=CONFIRMED))["rows"] == []


def test_a_later_change_to_another_value_is_flagged_again():
    from music_app.services.musicbrainz_correction_kinds import compare_album

    rows = compare_album(_album(artist_name="The Vela Orchestra", exceptions=CONFIRMED))["rows"]
    assert [row["field"] for row in rows] == ["album_artist"]


def test_an_exception_covers_only_the_musicbrainz_value_it_was_confirmed_against():
    from music_app.services.musicbrainz_correction_kinds import compare_album

    rows = compare_album(_album(release_credit="Vela Ensemble", exceptions=CONFIRMED))["rows"]
    assert [(row["field"], row["proposed_value"]) for row in rows] == [("album_artist", "Vela Ensemble")]


def test_a_removed_correction_stays_as_a_suggestion_and_never_applies_automatically():
    from music_app.services.musicbrainz_correction_kinds import compare_album

    # A case change applies automatically (the album is certainly its release: its one song pairs and agrees on
    # title and length), until the user removed it from the Edits Queue.
    album = _album(title="resolvance", artist_name="Vela", pairing={"match_quality": "order_exact", "pairing": {}},
                   media=[{"position": 1, "tracks": [{"position": 1, "title": "First Light", "length": 200000}]}],
                   tracks=[{"disc_number": 1, "track_number": 1, "title": "First Light", "artist": "Vela",
                            "duration_seconds": 200}])
    assert [row["mode"] for row in compare_album(album)["rows"]] == ["auto"]
    kept = {("album", 0, 0, "resolvance", "Resolvance"): "removed_correction"}
    assert [(row["kind"], row["mode"]) for row in compare_album({**album, "exceptions": kept})["rows"]] == [
        ("case", "review")]


def test_keeping_the_name_the_release_credits_is_no_difference():
    """An album keeps the name its release credits, so that name is never measured against
    the artist's main name."""
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    row = {"title": "Tall Pines", "artist_name": "Lumo Duo", "release_title": "Tall Pines",
           "artist_credit": [{"name": "Lumo Duo", "artist_name": "Vardakivi", "join_phrase": ""}],
           "media": [], "tracks": [], "match_quality": None, "track_pairing": None}
    assert compare_stored_album(row)["rows"] == []


def _release_row(**extra):
    return {"state": "release", "album_key": "signal-atlas", "release_title": "Signal Atlas", "group_title": "Signal Atlas",
            "artist_credit": [{"name": "Brackenfold Choir", "artist_name": "Brackenfold Choir", "joinphrase": ""}],
            "media": [{"position": 1, "tracks": [{"position": 1, "title": "First Light"},
                                                 {"position": 2, "title": "Harbor Song"}]}],
            "match_quality": "exact", "track_pairing": [], "track_order_differs": False, "disc_position": 1,
            "original_year": 2003, **extra}


def test_edit_tags_compares_each_field_against_the_matched_release():
    from music_app.services.musicbrainz_tag_warnings import editor_values

    tracks = [{"path": "Signal Atlas/01.flac", "disc_number": 1, "track_number": 1, "title": "First Lite"},
              {"path": "Signal Atlas/02.flac", "disc_number": 1, "track_number": 2, "title": "Harbor Song"}]

    values = editor_values(_release_row(), tracks)

    assert values == {"album_key": "signal-atlas", "release": "Brackenfold Choir – Signal Atlas (2003)", "album": "Signal Atlas",
                      "album_artist": "Brackenfold Choir", "tracks": {"Signal Atlas/01.flac": "First Light", "Signal Atlas/02.flac": "Harbor Song"},
                      "track_artists": dict.fromkeys(("Signal Atlas/01.flac", "Signal Atlas/02.flac"), "Brackenfold Choir")}


def test_edit_tags_compares_a_song_s_artist_with_the_song_s_own_credit():
    from music_app.services.musicbrainz_tag_warnings import editor_values

    row = _release_row()
    media = json.loads(json.dumps(row["media"]))
    media[0]["tracks"][1]["artist_credit"] = [{"name": "Oru Sund", "artist_name": "Oru Sund"}]
    tracks = [{"path": f"{number}.flac", "disc_number": 1, "track_number": number, "title": title}
              for number, title in ((1, "First Light"), (2, "Harbor Song"))]

    assert editor_values({**row, "media": media}, tracks)["track_artists"] == {
        "1.flac": "Brackenfold Choir", "2.flac": "Oru Sund"}
    nobody = [{"name": "Various Artists", "artist_name": "Various Artists"}]
    assert editor_values({**row, "artist_credit": nobody, "media": media}, tracks)["track_artists"] == {"2.flac": "Oru Sund"}


def test_a_release_group_match_compares_only_the_album_title():
    from music_app.services.musicbrainz_tag_warnings import editor_values

    values = editor_values(_release_row(state="release_group", release_title=None, artist_credit=None, media=None),
                           [{"path": "Signal Atlas/01.flac", "disc_number": 1, "track_number": 1, "title": "First Light"}])

    assert values == {"album_key": "signal-atlas", "release": "Signal Atlas (2003)", "album": "Signal Atlas", "album_artist": "", "tracks": {},
                      "track_artists": {}}


def test_an_album_without_a_match_has_nothing_to_compare():
    from music_app.services.musicbrainz_tag_warnings import editor_values

    assert editor_values({}, []) is None
