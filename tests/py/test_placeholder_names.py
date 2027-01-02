"""A tag that holds only what a ripper writes where it knows no name, in the languages such names come in."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_corrections_postgres import compare_stored_album
from music_app.services.placeholder_names import names_nothing, placeholder_number

TITLES = ("Dawn Over Slate", "Harbor Lights", "Paper Lanterns", "The Long Field")


@pytest.mark.parametrize("field, value", [
    ("title", "Pista 1"), ("title", "Titel 03"), ("title", "Piste n° 4"), ("title", "Дорожка 12"), ("title", "トラック5"), ("title", "[Traccia 7]"),
    ("title", "Ohne Titel"), ("title", "Без названия"), ("album", "Álbum desconocido (01/02/2003 4:05:06)"), ("album", "Unbekanntes Album"),
    ("album", "Неизвестный альбом"), ("artist", "Intérprete desconocido"), ("album_artist", "Unbekannter Künstler")])
def test_a_placeholder_is_known_in_other_languages(field, value):
    assert names_nothing(field, value)


@pytest.mark.parametrize("field, value", [
    *(("title", title) for title in ("Pista", "Pista de Baile 3", "Track Record", "Unknown Waters 2", "Trek 3", "Раз, два, трек", "")),
    ("album", "The Unknown Album Vol. 2"), ("artist", "The Unknown"), ("year", "Pista 1")])
def test_a_name_that_only_looks_like_one_stays_a_name(field, value):
    assert not names_nothing(field, value)


def test_its_number_is_the_tracks():
    assert [placeholder_number(title) for title in ("Pista 07", "Titel 12", "Harbor 7", None)] == [7, 12, None, None]


def test_it_is_replaced_whole_and_is_no_part_of_a_suite():
    media = [{"position": 1, "tracks": [{"position": n, "title": title, "length": 200_000} for n, title in enumerate(TITLES, 1)]}]
    files = [{"track_id": n, "disc_number": 1, "track_number": n, "title": f"Pista {n}", "artist": "Amberline", "duration_seconds": 200, "disc_subtitle": None}
             for n in range(1, 5)]
    pairing = [{"disc_number": 1, "track_number": n, "release_disc": 1, "release_position": n, "local_track_id": n} for n in range(1, 5)]
    compared = compare_stored_album({"state": "release", "release_title": "Amber Cedar", "title": "Amber Cedar", "artist_name": "Amberline", "media": media,
                                     "tracks": files, "match_quality": "order_exact", "track_pairing": pairing})

    assert [(row["proposed_value"], row["kind"]) for row in compared["rows"] if row["field"] == "title"] == [(title, "placeholder") for title in TITLES]
