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

    # A case change applies automatically, until the user removed it from the Edits Queue.
    album = _album(title="resolvance", artist_name="Vela")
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
