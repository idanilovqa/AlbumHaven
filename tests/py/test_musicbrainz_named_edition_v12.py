"""Matcher 12: a local title naming an edition and a disc ("X [Deluxe Edition] (Disc 2)") is that edition's disc,
not the group's earliest original."""
from __future__ import annotations

from music_app.services.musicbrainz_client import _group_release
from music_app.services.musicbrainz_release_identity import _choose_edition

GROUP = "7c1e2f4c-1d3a-4c5e-8f70-000000000001"
ORIGINAL = "7c1e2f4c-1d3a-4c5e-8f70-0000000000a1"
DELUXE = "7c1e2f4c-1d3a-4c5e-8f70-0000000000a2"
LATER_DELUXE = "7c1e2f4c-1d3a-4c5e-8f70-0000000000a3"
REMASTERED_DELUXE = "7c1e2f4c-1d3a-4c5e-8f70-0000000000a4"
SONGS = [("Harbour Fire", 233), ("Cedar Lantern", 198), ("Quiet Water", 305), ("Amber Road", 241)]
BONUS = [("Harbour Fire (Demo)", 240), ("Night Ferry", 211), ("Salt Bell", 187), ("Cedar Lantern (Live)", 260)]


def _medium(position, songs):
    return {"position": position, "tracks": [{"position": number, "title": title, "length": seconds * 1000}
                                             for number, (title, seconds) in enumerate(songs, start=1)]}


def _release(mbid, date, media, disambiguation=None):
    return {"id": mbid, "title": "Harbour Fire", "date": date, "disambiguation": disambiguation,
            "artist_credit": [], "media": media}


EDITIONS = [
    _release(ORIGINAL, "1973-04-13", [_medium(1, SONGS)]),
    _release(REMASTERED_DELUXE, "2001-03-21", [_medium(1, BONUS), _medium(2, SONGS)], "deluxe edition, remastered"),
    _release(DELUXE, "2001-03-27", [_medium(1, BONUS), _medium(2, SONGS)], "deluxe edition"),
    _release(LATER_DELUXE, "2001", [_medium(1, BONUS), _medium(2, SONGS)], "deluxe edition"),
]


class _Mirror:
    remaining = 100

    def call(self, method, mbid, *args, **kwargs):
        if method == "release_group_editions":
            return {"classification": "complete", "releases": EDITIONS}
        if method == "lookup_release_tracklist":
            return {"classification": "complete", "release": next(edition for edition in EDITIONS if edition["id"] == mbid)}
        raise AssertionError(method)


def _album(title):
    return {"title": title, "tracks": [{"title": name, "duration_seconds": seconds, "disc_number": 1, "track_number": number}
                                       for number, (name, seconds) in enumerate(SONGS, start=1)]}


def _choose(title):
    result = {"release_group_mbid": GROUP, "release_mbid": ORIGINAL, "disc_position": None}
    release = _choose_edition(_album(title), result, EDITIONS[0], _Mirror(), {}, {}, ("", ""), original_year=1973)
    return release["id"], result["disc_position"], result["edition"]["match_quality"]


def test_a_title_naming_an_edition_and_a_disc_is_that_editions_disc_named_exactly_and_earliest():
    assert _choose("Harbour Fire [Deluxe Edition] (Disc 2)") == (DELUXE, 2, "order_exact")
    assert _choose("Harbour Fire (Deluxe Edition) CD2") == (DELUXE, 2, "order_exact")


def test_a_title_naming_no_edition_or_a_disc_that_does_not_hold_the_files_keeps_the_original():
    assert _choose("Harbour Fire")[:2] == (ORIGINAL, None)
    assert _choose("Harbour Fire (Disc 2)")[:2] == (ORIGINAL, None)
    assert _choose("Harbour Fire [Deluxe Edition] (Disc 1)")[:2] == (ORIGINAL, None)
    assert _choose("Harbour Fire [Collector's Edition] (Disc 2)")[:2] == (ORIGINAL, None)


def test_a_group_browse_keeps_each_releases_edition_name():
    raw = {"id": DELUXE, "title": "Harbour Fire", "date": "2001", "disambiguation": "deluxe edition", "media": []}
    assert _group_release(raw)["disambiguation"] == "deluxe edition"
