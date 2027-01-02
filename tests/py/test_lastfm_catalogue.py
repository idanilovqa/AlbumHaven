"""Reading Last.fm's public pages: names and numbers as sent, and a missing page told from a failure."""
from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest

from music_app.services import lastfm_catalogue as catalogue
from music_app.services.lastfm import LastfmError


@pytest.fixture
def answers(monkeypatch):
    sent = []
    replies = {}

    def post(_config, method, params):
        sent.append((method, params))
        reply = replies[method]
        if isinstance(reply, Exception):
            raise reply
        return ET.fromstring(reply)

    monkeypatch.setattr(catalogue, "_post_lastfm", post)
    return sent, replies


def test_an_artists_totals_are_read_without_autocorrection(answers):
    sent, replies = answers
    replies["artist.getInfo"] = ("<lfm status='ok'><artist><name>The Band</name><mbid>m-1</mbid>"
                                 "<stats><listeners>120</listeners><playcount>4500</playcount></stats></artist></lfm>")
    assert catalogue.get_artist_totals({}, "The Band") == catalogue.ArtistTotals("The Band", "m-1", 4500, 120)
    assert sent == [("artist.getInfo", {"artist": "The Band", "autocorrect": 0})]


def test_signs_that_last_fm_decodes_twice_reach_it_as_they_are(answers):
    sent, replies = answers
    replies["artist.getInfo"] = replies["track.getInfo"] = LastfmError("Not found", code=6)
    replies["artist.getTopTracks"] = "<lfm><toptracks totalPages='0'/></lfm>"
    catalogue.get_artist_totals({}, "Band + Friends")
    catalogue.get_artist_tracks({}, "Band + Friends")
    catalogue.get_song({}, "Band + Friends", "100% + 1")
    assert [params["artist"] for _method, params in sent] == ["Band %2B Friends"] * 3
    assert sent[-1][1]["track"] == "100%25 %2B 1"


def test_a_page_last_fm_does_not_have_is_none_and_another_failure_is_raised(answers):
    _sent, replies = answers
    replies["artist.getInfo"] = LastfmError("The artist you supplied could not be found", code=6)
    assert catalogue.get_artist_totals({}, "Nobody") is None
    replies["artist.getInfo"] = LastfmError("Rate limit exceeded", code=29, retryable=True)
    with pytest.raises(LastfmError):
        catalogue.get_artist_totals({}, "Nobody")


def test_tracks_albums_similar_artists_and_tags_keep_names_and_numbers_only(answers):
    _sent, replies = answers
    replies["artist.getTopTracks"] = ("<lfm><toptracks totalPages='3'><track><name>Harbour</name>"
                                      "<playcount>90</playcount><listeners>30</listeners><image>x</image></track>"
                                      "<track><name></name><playcount>1</playcount></track></toptracks></lfm>")
    replies["artist.getTopAlbums"] = ("<lfm><topalbums totalPages='1'><album><name>First</name>"
                                      "<playcount>700</playcount></album></topalbums></lfm>")
    replies["artist.getSimilar"] = ("<lfm><similarartists><artist><name>Other Band</name><match>0.75</match>"
                                    "</artist></similarartists></lfm>")
    replies["artist.getTopTags"] = "<lfm><toptags><tag><name>prog</name><count>100</count></tag></toptags></lfm>"
    assert catalogue.get_artist_tracks({}, "The Band") == ([catalogue.PageItem("Harbour", 90, 30)], 3)
    assert catalogue.get_artist_albums({}, "The Band") == ([catalogue.PageItem("First", 700)], 1)
    assert catalogue.get_similar_artists({}, "The Band", 25) == [catalogue.SimilarArtist("Other Band", 0.75)]
    assert catalogue.get_artist_tags({}, "The Band") == [("prog", 100)]


def test_the_chart_and_a_genres_artists_are_listed_in_order(answers):
    _sent, replies = answers
    replies["chart.getTopArtists"] = ("<lfm><artists><artist><name>Top Band</name><playcount>9</playcount>"
                                      "<listeners>3</listeners><mbid/></artist></artists></lfm>")
    replies["tag.getTopArtists"] = "<lfm><topartists><artist><name>Prog Band</name></artist></topartists></lfm>"
    assert catalogue.get_chart_artists({}, 100) == [catalogue.ArtistTotals("Top Band", "", 9, 3)]
    assert catalogue.get_tag_artists({}, "prog", 50) == ["Prog Band"]
