"""An album the app has met is looked up once, by its id where that is known, and only for what it lacks."""
from __future__ import annotations

import io

import pytest
from PIL import Image

from music_app.services import release_album_facts
from music_app.services.release_met_albums import look_up_album

GROUP, EDITION, ARTIST = (f"0b9a6cb4-5c1d-4d9e-8f0a-3f6f3c0a1b2{end}" for end in "cde")
ALBUM = {"artist": "Northlight", "title": "Low Water", "release_mbid": None, "release_group_mbid": None,
         "needs_facts": True, "needs_cover": True, "pictures": []}


def _picture() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (500, 500)).save(buffer, format="JPEG")
    return buffer.getvalue()


@pytest.fixture
def asked(monkeypatch):
    """MusicBrainz knows one album; every address it is asked at is noted."""
    addresses: list[str] = []
    credit = [{"name": "Northlight", "artist": {"id": ARTIST, "name": "Northlight"}}]
    media = [{"position": 1, "tracks": [{"position": 1, "title": "Ebb", "length": 200_000}]}]

    def get_json(url, *_args, **_kwargs):
        addresses.append(url)
        if "/release-group?" in url:
            return {"release-groups": [{"id": GROUP, "title": "Low Water", "artist-credit": credit, "releases": [{"id": EDITION}]}]}, {}
        return {"media": media, "release-group": {"id": GROUP}, "artist-credit": credit}, {}

    monkeypatch.setattr(release_album_facts.musicbrainz_http, "get_json", get_json)
    return addresses


def _look_up(album, *, pictures=()):
    fetched, searched = [], []
    found = look_up_album({}, {**ALBUM, **album}, fetch=lambda url: (fetched.append(url), _picture() if url in pictures else None)[1],
                          search=lambda *names: searched.append(names))
    return found, fetched, searched


FRONT = f"https://coverartarchive.org/release-group/{GROUP}/front-500"


def test_a_cover_the_archive_has_is_taken_without_a_search(asked):
    found, _fetched, searched = _look_up({}, pictures={FRONT})
    assert (found.facts["release_group_mbid"], found.facts["release_mbid"], found.facts["artist_mbid"]) == (GROUP, EDITION, ARTIST)
    assert [cover["source"] for cover in found.covers] == ["archive"] and searched == []


def test_a_shops_name_for_a_coloured_record_still_finds_the_album_and_its_own_spelling(asked):
    """Owner (2027-01-01): many shop editions opened without tracks: nobody lists "Low Water Orange"."""
    for title in ("LOW WATER (2026 Edition", "Low Water Blood Red Cloudy", "Low Water Pink/Purple"):
        found, _fetched, _searched = _look_up({"title": title, "needs_cover": False})
        assert found.facts and (found.facts["title"], found.facts["credited"]) == ("Low Water", "Northlight")


def test_a_known_edition_is_read_by_its_id_and_never_searched_for(asked):
    found, _fetched, _searched = _look_up({"release_mbid": EDITION, "needs_cover": False})
    assert found.facts["release_group_mbid"] == GROUP and len(found.facts["tracks"]) == 1
    assert len(asked) == 1 and f"/release/{EDITION}?" in asked[0]


def test_an_album_that_lacks_only_its_cover_is_not_asked_about_again(asked):
    found, fetched, searched = _look_up({"needs_facts": False, "release_group_mbid": GROUP})
    assert asked == [] and fetched == [FRONT] and searched == [("Northlight", "Low Water")]
    assert found.asked_cover and not found.asked_facts and found.covers == ()


def test_all_good_covers_are_kept_the_archives_first(asked):
    site = "https://site.example/cover.jpg"
    found, _fetched, _searched = _look_up({"pictures": [site]}, pictures={FRONT, site})
    assert [cover["source"] for cover in found.covers] == ["archive", "site"]


def test_nothing_is_searched_for_by_name_while_musicbrainz_does_not_answer(monkeypatch):
    monkeypatch.setattr(release_album_facts.musicbrainz_http, "get_json", lambda *_a, **_k: (None, {"status": "http_503"}))
    found, fetched, searched = _look_up({})
    assert found.busy and not found.asked_cover and fetched == searched == []


def test_a_doubtful_name_is_asked_about_last_and_only_a_good_picture_is_taken(asked):
    site, loose, chosen = "https://site.example/cover.jpg", "https://loose.example/1.jpg", []

    def look_up(pictures, good):
        return look_up_album({}, {**ALBUM, "needs_facts": False, "pictures": pictures}, fetch=lambda url: _picture() if url in good else None,
                             search=lambda *_names: None, choose=lambda album: (chosen.append(album["title"]), (loose, "7,8"))[1])

    assert [cover["url"] for cover in look_up([site], {site, loose}).covers] == [site] and chosen == []
    found = look_up([], {loose})
    assert [cover["url"] for cover in found.covers] == [loose] and found.judged == "7,8" and chosen == ["Low Water"]
    found = look_up([], set())
    assert found.covers == () and found.judged == "7,8"
