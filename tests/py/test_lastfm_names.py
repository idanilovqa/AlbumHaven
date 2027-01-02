import pytest

from music_app.services.song_names import artist_key
from music_app.services.lastfm_names import Page, album_keys, name_keys, one_artist, track_keys


@pytest.mark.parametrize("noisy", [
    "Bright Harbour - Tidewater", "Tidewater (Bright Harbour)", "Tidewater [Bright Harbour, 1969]",
    "Tidewater (Bright Harbour Deluxe Edition)", "The Lanterns - Tidewater", "The Lanterns - Bright Harbour - 03 - Tidewater",
    "Tidewater (1969)", "Tidewater - Remastered 2009 [Bright Harbour]",
])
def test_a_title_with_its_album_artist_number_or_year_counts_for_the_song(noisy):
    keys = track_keys("The Lanterns", {"Tidewater": 900, noisy: 20}, ["bright harbour"])
    assert keys[noisy] == keys["Tidewater"] == "tidewater"


@pytest.mark.parametrize("other", [
    "Tidewater (Live)", "Tidewater (Live at Bright Harbour)", "Tidewater Blues", "Tidewater, Part 2",
    "Bright Harbour", "Bright Harbour (Live)", "Bright Harbour - Overture",
])
def test_another_version_or_song_keeps_its_own_key(other):
    keys = track_keys("The Lanterns", {"Tidewater": 900, other: 20}, ["bright harbour"])
    assert keys[other] != "tidewater"


def test_a_version_is_no_noise_though_an_album_is_called_like_it():
    plays = {"Tidewater": 900, "Tidewater (Live)": 20, "Tidewater - Demo": 10, "Tidewater - Acoustic": 5}
    assert len(set(track_keys("The Lanterns", plays, ["live", "demo", "acoustic"]).values())) == 4


def test_a_part_that_is_a_better_known_song_is_no_noise():
    plays = {"The Night": 100, "Silver Rooms": 900, "The Night: Silver Rooms": 50}
    assert track_keys("The Lanterns", plays, ["silver rooms"])["The Night: Silver Rooms"] != "the night"


def test_a_name_every_album_has_is_told_by_its_album():
    keys = track_keys("The Lanterns", {"End Title": 900, "Bright Harbour (End Title)": 50}, ["bright harbour"])
    assert len(set(keys.values())) == 2


def test_the_plain_name_must_be_the_one_played_more():
    # Nothing says that the rare "Tidewater" is the song everyone knows under the longer name.
    keys = track_keys("The Lanterns", {"Tidewater": 5, "Tidewater (Bright Harbour)": 900}, ["bright harbour"])
    assert keys["Tidewater (Bright Harbour)"] == "tidewater bright harbour"


@pytest.mark.parametrize("noisy", [
    "Bright Harbour (Deluxe Edition)", "Bright Harbour (1969)", "1969 - Bright Harbour", "[1969] Bright Harbour",
    "Bright Harbour 1969", "The Lanterns - Bright Harbour", "The Lanterns - 1969 - Bright Harbour",
    "Bright Harbour CD1", "Bright Harbour (50th Anniversary Edition)",
])
def test_an_album_with_its_edition_year_or_artist_is_the_album(noisy):
    assert album_keys("The Lanterns", {"Bright Harbour": 900, noisy: 20})[noisy] == "bright harbour"


def test_years_that_name_the_albums_keep_them_apart():
    keys = album_keys("The Lanterns", {"1984": 900, "Live 1969": 50, "Live 1970": 40, "Bright Harbour (Live)": 30})
    assert len(set(keys.values())) == 4


def _page(name, mbid="", listeners=500, songs=()):
    return Page(1, name, mbid, listeners, frozenset(songs))


SONGS = ("tidewater", "silver rooms", "low sun", "the ferry")


@pytest.mark.parametrize("left, right", [
    (_page("(Lanterns)"), _page("The Lanterns", "a", 90000)),
    (_page("Lanterns, The"), _page("The Lanterns", "a", 90000)),
    (_page("Moré"), _page("More", "a", 90000)),
    (_page("Lanterns", "a", 9000), _page("The Lanterns", "b", 9050)),
    (_page("Hollis,Ada", songs=SONGS), _page("Ada Hollis", "a", 90000, SONGS)),
    (_page("Ada Holliss", songs=SONGS[:3]), _page("Ada Hollis", "a", 90000, SONGS)),
    *((_page(f"Lanterns{joint}Ada Moss"), _page("Lanterns & Ada Moss", "a", 900))
      for joint in (" + ", ", ", " / ", " and ", " feat. ", " ft ", " with ")),
    (_page("Ada Moss + Lanterns"), _page("Lanterns feat. Ada Moss")),
])
def test_one_artist_under_two_names(left, right):
    assert one_artist(left, right) and one_artist(right, left)


@pytest.mark.parametrize("left, right", [
    (_page("Lanterns", "a", 9000), _page("The Lanterns", "b", 60000)),
    (_page("Ada Moss", songs=SONGS), _page("Moss Ada", songs=SONGS)),
    (_page("Ada Holliss"), _page("Ada Hollis", "a", 90000, SONGS)),
    (_page("Ada Holliss", songs=("tidewater", "x", "y", "z")), _page("Ada Hollis", "a", 90000, SONGS)),
    (_page("Ada Hollis", "a", 9000, SONGS), _page("Ada Hollis & The Current", "b", 700, SONGS)),
    (_page("Ada Hollis", songs=SONGS), _page("Ada Hollis Band", songs=SONGS)),
    (_page("Lanterns & Ada Moss"), _page("Lanterns")),
    (_page("Lanterns & Ada Moss"), _page("Lanterns & Ada Vale")),
    (_page("Lanterns & Ada Moss"), _page("Lanterns Ada Moss")),
])
def test_two_artists_stay_two(left, right):
    assert not one_artist(left, right) and not one_artist(right, left)


def test_every_way_to_write_a_joint_credit_is_looked_for_from_another():
    ways = [way for one, other in (("Lanterns", "Ada Moss"), ("Ada Moss", "Lanterns")) for way in (
        f"{one} + {other}", f"{one}, {other}", f"{one} & {other}", f"{one} feat. {other}", f"{one} with {other}")]
    # A page finds the others by their own keys, from one side at least.
    assert [(left, right) for left in ways for right in ways if artist_key(right) not in name_keys(left)
            and artist_key(left) not in name_keys(right)] == []


def test_a_turned_name_is_looked_for_from_both_sides():
    assert set(name_keys("Hollis, Ada")) == set(name_keys("Ada Hollis")) == {"hollis ada", "ada hollis"}
    assert name_keys("Lanterns, The")[1] == "lanterns"


@pytest.mark.parametrize("name", ["TIDE:s", "T.I.D.E.S", "Tides CD1", "TIDE:s (Disc 2)", "Tides (Tides)", "The Tides",
                                  "Tides Digital Special Edition", "Tides - Bonus Disc", "TIDE:s [Japan Bonus Tracks]",
                                  "Tides (with 2 Bonus Tracks)", "Tides (Bonus Track Edition)"])
def test_an_album_is_one_wherever_its_letters_are_parted_and_whatever_its_disc(name):
    keys = album_keys("Band", {"Tides": 900, name: 400})
    assert keys[name] == keys["Tides"] == "tides"


def test_a_bonus_disc_is_its_albums_and_an_album_called_bonus_keeps_its_name():
    assert album_keys("Band", {"Tides - Bonus Disc": 40, "Bonus Tracks": 90, "No Bonus": 5}) == {
        "Tides - Bonus Disc": "tides", "Bonus Tracks": "bonus tracks", "No Bonus": "no bonus"}


def test_numbers_parted_otherwise_are_other_numbers():
    keys = album_keys("Band", {"Volume 1 0": 900, "Volume 10": 400})
    assert len(set(keys.values())) == 2


def test_a_name_that_joins_a_noisy_one_ends_where_that_one_went():
    keys = album_keys("Harbour Lights", {"Lanterns": 1000, "2003 Lanterns": 50, "Harbour Lights - 2003 Lanterns": 5})
    assert set(keys.values()) == {"lanterns"}
