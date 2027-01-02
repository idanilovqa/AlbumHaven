import pytest

from music_app.services.song_names import (
    album_key,
    alike, artist_key, main_artist_key, numbers_in, plain_words, with_guest_in, within_typo_distance)


@pytest.mark.parametrize("artist, title, in_title, in_artist", [
    ("Band feat. Ada", "Song", ("Band", "Song (feat. Ada)"), ("Band feat. Ada", "Song")),
    ("Band", "Song (feat. Ada)", ("Band", "Song (feat. Ada)"), ("Band feat. Ada", "Song")),
    ("Band", "Song ft. Ada (Live)", ("Band", "Song ft. Ada (Live)"), ("Band feat. Ada", "Song (Live)")),
    ("Band ft Ada & Co", "Song", ("Band", "Song (feat. Ada & Co)"), ("Band ft Ada & Co", "Song")),
    ("Band feat. Ada", "Song [feat. Ada]", ("Band", "Song [feat. Ada]"), ("Band feat. Ada", "Song")),
    ("Tiny Feat", "Feature", ("Tiny Feat", "Feature"), ("Tiny Feat", "Feature")),
    ("Feat. Ada", "(feat. Ada)", ("Feat. Ada", "(feat. Ada)"), ("Feat. Ada", "(feat. Ada)"))])
def test_a_guest_is_put_where_it_is_wanted_and_none_is_added(artist, title, in_title, in_artist):
    assert (with_guest_in("title", artist, title), with_guest_in("artist", artist, title)) == (in_title, in_artist)


@pytest.mark.parametrize(("left", "right", "same"), [
    ("river", "rivre", True),  # a swap counts once
    ("river", "rover", True),
    ("river", "rovar", False),
    ("rive", "rove", False),  # too short to tell a slip from another word
    ("lantern gate", "lantren gatte", True),
    ("lantern gate", "lentren gatte", False),
])
def test_a_typo_is_one_slip_or_two_in_a_long_name(left, right, same):
    assert within_typo_distance(left, right) is within_typo_distance(right, left) is same


@pytest.mark.parametrize(("name", "main"), [
    ("The Lantern feat. Ada Moss", "lantern"), ("Lantern (ft. Ada)", "lantern"), ("Lantern Featuring Ada", "lantern"),
    ("Lantern feat.Ada", "lantern"), ("Tiny Feat", ""), ("Feat", ""), ("Ft. Harbour", ""), ("Lantern & Ada", "")])
def test_an_artist_named_with_a_guest_is_told_from_one_whose_name_has_the_word(name, main):
    assert main_artist_key(artist_key(name)) == main


def test_numbers_read_alike_as_words_digits_and_numerals():
    assert plain_words("twenty five pt iv") == ["25", "part", "4"]
    assert numbers_in("track no 07 eleven") == ["7", "11"]


def test_likeness_has_a_bar_the_caller_can_lower():
    assert alike("silver harbour", "silver harbor")
    assert not alike("silver harbour", "golden harbour")
    assert alike("silver harbour", "golden harbour", 0.5)


@pytest.mark.parametrize("title, key", [
    ("Night Ferry [Disc 2: Lanterns]", "night ferry"), ("Night Ferry - CD 2 - Lanterns", "night ferry"),
    ("Night Ferry (Disc 1) - Lanterns", "night ferry"), ("Night Ferry (CD 1 of 2)", "night ferry"),
    ("Night Ferry (Disc Two)", "night ferry"), ("Night Ferry - Bonus Disc", "night ferry"),
    ("Night Ferry (Disc 2: Live)", "night ferry disc 2 live"), ("Night Ferry - CD 2 - Acoustic", "night ferry cd 2 acoustic"),
    ("Night Ferry (Disco Mix)", "night ferry disco mix"), ("CD 2 - Lanterns", "cd 2 lanterns"), ("Disc 1", "disc 1"),
])
def test_a_disc_with_a_name_of_its_own_counts_for_its_album(title, key):
    assert album_key(title) == key
