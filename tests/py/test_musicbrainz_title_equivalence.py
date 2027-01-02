"""Track titles that are one song written another way: a suite's numbered head in words, a subtitle in
nested brackets. Each fixture is named for the library album whose shape it copies, with invented titles."""
from __future__ import annotations

from music_app.services.musicbrainz_evidence import album_signals, work_titles
from music_app.services.musicbrainz_track_order import same_track_title

# album_3190: three suites, each track headed by its suite's number in words and name; the release
# lists the movements alone.
ALBUM_3190_LOCAL = [("One: Harbour Ensnared - Harbour - A Theme", 68), ("One: Harbour Ensnared - Waiting for the Tide", 374),
                    ("One: Harbour Ensnared - Glass Mind", 240), ("Two: Harbour Escapes - Dusk at Noon", 110),
                    ("Two: Harbour Escapes - Prelude Lost", 113), ("Two: Harbour Escapes - Gift of the Lamp", 368),
                    ("Three: Harbour Enlightened - Love Theme From Number Nine", 427),
                    ("Three: Harbour Enlightened - Harbour - An End", 137)]
ALBUM_3190_RELEASE = [("Harbour: A Theme", 65), ("Waiting for the Tide", 372), ("Glass Mind", 240),
                      ("Dusk at Noon", 110), ("Prelude Lost", 130), ("Gift of the Lamp", 370),
                      ("Love Theme From \u201cNumber Nine\u201d", 450), ("Harbour: An End", 120)]


def test_album_3190_a_suite_head_numbered_in_words_is_a_work_the_movement_follows():
    titles = [title for title, _seconds in ALBUM_3190_LOCAL]
    works = work_titles(titles)
    assert {"one harbour ensnared", "two harbour escapes", "three harbour enlightened"} <= works
    for (local, _), (remote, _) in zip(ALBUM_3190_LOCAL, ALBUM_3190_RELEASE):
        assert same_track_title(local, remote, works), (local, remote)


def test_album_3190_every_movement_agrees_so_the_tracklist_is_the_release():
    album = {"title": "Number Nine", "year": 2009,
             "tracks": [{"title": title, "duration_seconds": seconds, "track_number": number}
                        for number, (title, seconds) in enumerate(ALBUM_3190_LOCAL, start=1)]}
    remote = {"date": "2009-06-21", "track_count": 8,
              "tracks": [{"title": title, "length": seconds * 1000} for title, seconds in ALBUM_3190_RELEASE]}
    assert {"track_list", "track_count"} <= album_signals(album, remote)


def test_album_3190_negative_another_suite_movement_never_agrees():
    works = work_titles([title for title, _seconds in ALBUM_3190_LOCAL])
    assert not same_track_title("One: Harbour Ensnared - Glass Mind", "Waiting for the Tide", works)


# album_3781: a two-song single whose release titles carry a broadcast note in brackets that hold
# quotation brackets of their own.
def test_album_3781_a_subtitle_in_nested_brackets_leaves_the_song_title():
    assert same_track_title("\u3046\u307e\u306a\u307f\u3067\u3002",
                            "\u3046\u307e\u306a\u307f\u3067\u3002(\u30c6\u30ec\u30d3\u300c\u6625\u306e\u6b4c\u300d\u30c6\u30fc\u30de)")
    assert same_track_title("Glass Gate", "Glass Gate (theme of \u201cNight Show\u201d [late edition])")
    assert not same_track_title("Glass Gate", "Glass Garden (theme of [Night Show])")


# album_3780 / album_409990 / album_5320: local tags in romaji (English in brackets), the release in
# Japanese. A long vowel may be written or not ("Todai" / "Toudai").
def test_album_3780_a_romaji_title_reads_as_the_japanese_release_title():
    assert same_track_title("Aoi Todai", "\u9752\u3044\u706f\u53f0")
    assert same_track_title("Shizuka na Minato", "\u9759\u304b\u306a\u6e2f")


def test_album_409990_a_romaji_title_with_its_english_in_brackets_reads_as_the_japanese_one():
    assert same_track_title("Tooi Hoshi no Uta (Song of a Far Star)", "\u9060\u3044\u661f\u306e\u6b4c")


def test_album_5320_negative_another_japanese_song_never_reads_as_the_romaji_title():
    assert not same_track_title("Aoi Todai", "\u9759\u304b\u306a\u6e2f")
    assert not same_track_title("Kumo no Michi", "\u9060\u3044\u661f\u306e\u6b4c")


def test_album_3780_romaji_titles_make_the_japanese_tracklist_the_albums():
    album = {"title": "Shizuka na Minato", "year": 2006,
             "tracks": [{"title": "Shizuka na Minato", "duration_seconds": 226, "track_number": 1},
                        {"title": "Aoi Todai", "duration_seconds": 230, "track_number": 2}]}
    remote = {"first_release_date": "2006", "track_count": 2,
              "tracks": [{"title": "\u9759\u304b\u306a\u6e2f", "length": None},
                         {"title": "\u9752\u3044\u706f\u53f0", "length": None}]}
    assert "track_list" in album_signals(album, remote)
