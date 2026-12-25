import pytest

from music_app.services.song_names import alike, numbers_in, plain_words, within_typo_distance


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


def test_numbers_read_alike_as_words_digits_and_numerals():
    assert plain_words("twenty five pt iv") == ["25", "part", "4"]
    assert numbers_in("track no 07 eleven") == ["7", "11"]


def test_likeness_has_a_bar_the_caller_can_lower():
    assert alike("silver harbour", "silver harbor")
    assert not alike("silver harbour", "golden harbour")
    assert alike("silver harbour", "golden harbour", 0.5)
