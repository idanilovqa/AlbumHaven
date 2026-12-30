from __future__ import annotations

import pytest

from music_app.services.edition_title_normalization import (
    split_edition,
    match_official_edition_title,
    parse_edition_title,
    reviewable_edition_title,
    dropped_edition,
    names_edition,
    says_edition,
    split_edition,
    title_with_edition,
    compared_title,
    with_edition,
    without_edition_words,
)


@pytest.mark.parametrize(
    ("title", "canonical_title", "edition"),
    [
        ("300 (The Collector's Edition)", "300", "The Collector's Edition"),
        ("Album [Deluxe Edition]", "Album", "Deluxe Edition"),
        ("Album (40th Anniversary Edition)", "Album", "40th Anniversary Edition"),
        ("Album (Expanded & Remastered)", "Album", "Expanded & Remastered"),
        ("Album [Limited Tour Edition]", "Album", "Limited Tour Edition"),
        (
            "Идём на Восток! [Подарочное издание]",
            "Идём на Восток!",
            "Подарочное издание",
        ),
        (
            "Попытка к бегству (издание 2011)",
            "Попытка к бегству",
            "издание 2011",
        ),
        ("Альбом (Переиздание 2015)", "Альбом", "Переиздание 2015"),
    ],
)
def test_parse_edition_title_extracts_only_terminal_high_confidence_editions(
    title,
    canonical_title,
    edition,
):
    assert parse_edition_title(title) == {
        "title": canonical_title,
        "edition": edition,
    }


@pytest.mark.parametrize(
    "title",
    [
        "Album (2024)",
        "Album (Part II)",
        "Album [Volume 2]",
        "Album (Act I)",
        "Album (Disc 2)",
        "Album (Season 3)",
        "Lost: Season 5 (Original Television Soundtrack)",
        "Album (Deluxe Soundtrack Edition)",
        "The Journey Continues (Live)",
        "Track (Remastered)",
        "(Deluxe Edition)",
        "Album (Deluxe Edition]",
        "Album [Deluxe Edition)",
        "Album (Deluxe Edition) extra",
        "Издание книги",
    ],
)
def test_parse_edition_title_rejects_identity_and_release_type_false_positives(title):
    assert parse_edition_title(title) is None


def test_official_release_title_must_exactly_confirm_the_shorter_title():
    assert match_official_edition_title(
        "Album (Deluxe Edition)",
        official_title="Album",
        source_id="musicbrainz-release-id",
    ) == {
        "title": "Album",
        "edition": "Deluxe Edition",
        "source_id": "musicbrainz-release-id",
    }
    assert match_official_edition_title(
        "Album (Deluxe Edition)",
        official_title="Album (Deluxe Edition)",
        source_id="musicbrainz-release-id",
    ) is None
    assert match_official_edition_title(
        "Album (Deluxe Edition)",
        official_title="Different Album",
        source_id="musicbrainz-release-id",
    ) is None
    assert match_official_edition_title(
        "Album (Deluxe Edition)",
        official_title="Album",
        source_id="",
    ) is None


def test_reviewable_edition_title_requires_no_conflicting_existing_edition():
    assert reviewable_edition_title(
        "Album (Deluxe Edition)", ""
    ) == {"title": "Album", "edition": "Deluxe Edition"}
    assert reviewable_edition_title(
        "Album (Deluxe Edition)", "Deluxe Edition"
    ) == {"title": "Album", "edition": "Deluxe Edition"}
    assert reviewable_edition_title(
        "Album (Deluxe Edition)", "Standard Edition"
    ) is None


@pytest.mark.parametrize("title, plain, edition", [
    ("Quiet Harbour (Deluxe Edition)", "Quiet Harbour", "Deluxe Edition"),
    ("Quiet Harbour [2011 Remaster]", "Quiet Harbour", "2011 Remaster"),
    ("Quiet Harbour (Remastered 2006)", "Quiet Harbour", "Remastered 2006"),
    ("Quiet Harbour {Limited}", "Quiet Harbour", "Limited"),
    ("Quiet Harbour (30th Anniversary)", "Quiet Harbour", "30th Anniversary"),
    ("Quiet Harbour (Expanded & Remastered)", "Quiet Harbour", "Expanded & Remastered"),
    ("Quiet Harbour [Limited Tour Edition]", "Quiet Harbour", "Limited Tour Edition"),
    ("Quiet Harbour - Limited Edition", "Quiet Harbour", "Limited Edition"),
    ("Quiet Harbour: Deluxe Edition", "Quiet Harbour", "Deluxe Edition"),
    ("Quiet Harbour (Deluxe) [Remastered]", "Quiet Harbour", "Deluxe, Remastered"),
    ("Тихая гавань (Юбилейное издание)", "Тихая гавань", "Юбилейное издание"),
    # What names another recording, a part, a disc or a soundtrack stays, whatever shares its brackets.
    ("Quiet Harbour (Live, 2011 Remaster)", "Quiet Harbour (Live)", "2011 Remaster"),
    ("Quiet Harbour (Live Deluxe Edition)", "Quiet Harbour (Live)", "Deluxe Edition"),
    ("Quiet Harbour (Part 2, Deluxe)", "Quiet Harbour (Part 2)", "Deluxe"),
    ("Quiet Harbour [Deluxe Edition] (Disc 2)", "Quiet Harbour (Disc 2)", "Deluxe Edition"),
    ("Quiet Harbour (Demo) [Deluxe]", "Quiet Harbour (Demo)", "Deluxe"),
    # An edition named for its new mix is an edition; a remix, and an edition of remixes, is another recording.
    ("Quiet Harbour (20th Anniversary Edition Remix)", "Quiet Harbour", "20th Anniversary Edition Remix"),
    ("Quiet Harbour [Deluxe Edition 2018 Mix]", "Quiet Harbour", "Deluxe Edition 2018 Mix"),
])
def test_an_edition_leaves_the_title_and_what_names_a_recording_stays(title, plain, edition):
    assert split_edition(title) == (plain, edition)


@pytest.mark.parametrize("title", [
    "Quiet Harbour", "Quiet Harbour (Live)", "Quiet Harbour (Remix)", "Quiet Harbour (Demos)", "Quiet Harbour (Acoustic)",
    "Quiet Harbour (2018 Remix)", "Quiet Harbour (Live Edition Remix)",
    "Quiet Harbour, Part 2", "Quiet Harbour (Vol. 3)", "Happy Anniversary", "Quiet Harbour - Anniversary",
    "Quiet Harbour (Deluxe Live Edition)", "Quiet Harbour (10th Anniversary Concert)", "Songs (For Our Anniversary)",
    "Quiet Harbour (Deluxe Soundtrack Edition)", "Unlimited", "(Deluxe Edition)", "Deluxe", "Quiet Harbour Deluxe", "", None,
])
def test_a_title_that_names_no_edition_apart_is_whole(title):
    assert split_edition(title) == (title or "", "")


@pytest.mark.parametrize("title, plain, edition", [
    ("Harbour (Expanded Edition) [Disc 2]", "Harbour [Disc 2]", "Expanded Edition"),
    ("Harbour (1995 Limited, Japan)", "Harbour", "1995 Limited, Japan"),
    ("Harbour (Part 2, Deluxe)", "Harbour (Part 2)", "Deluxe"), ("Harbour (Live Deluxe Edition)", "Harbour (Live)", "Deluxe Edition"),
    ("Harbour (Night Ferry, Amber)", "Harbour (Night Ferry, Amber)", ""), ("(Deluxe)", "(Deluxe)", "")])
def test_what_stands_beside_an_edition_goes_with_it_but_a_part_a_disc_or_a_version(title, plain, edition):
    assert split_edition(title) == (plain, edition)


def test_a_dropped_edition_is_the_one_only_the_first_title_names():
    assert dropped_edition("Harbour (Deluxe Edition)", "Harbour") == "Deluxe Edition"
    assert dropped_edition("Harbour (Deluxe Edition)", "Harbour: Deluxe Edition") == ""
    assert dropped_edition("Harbour 2011 Remaster", "Harbour") == "2011 Remaster"
    assert dropped_edition("Harbour (Deluxe Live Edition)", "Harbour") == "Deluxe Live Edition"
    assert dropped_edition("Happy Anniversary", "Harbour") == dropped_edition("Harbour (Live)", "Harbour") == ""
    assert names_edition("Harbour (Deluxe)") and names_edition("Happy Anniversary") and not names_edition("Harbour (Live)")


def test_a_note_is_read_without_the_words_editions_are_named_by():
    assert without_edition_words("2011 Re-mastered, Super Deluxe Digipak").split() == [",", "Digipak"]
    assert without_edition_words("Юбилейное переиздание с открытками").split() == ["с", "открытками"]
    assert without_edition_words("Remasterpiece Limitedness") == "Remasterpiece Limitedness", "whole words only"
    assert says_edition("Cloth Bound Edition") and says_edition("Издание") and not says_edition("2011 Remaster")


def test_a_title_names_the_editions_of_its_tag_again_and_no_other_word():
    assert title_with_edition("Harbour", "Japan, 2011 Remaster") == "Harbour (2011 Remaster)"
    assert title_with_edition("Harbour (Deluxe)", "Deluxe") == "Harbour (Deluxe)"
    assert title_with_edition("Harbour", "Japan") == title_with_edition("Harbour", None) == "Harbour"
    assert title_with_edition(None, "Deluxe") == ""


def test_a_release_is_looked_for_under_the_version_the_edition_tag_alone_names():
    assert compared_title("Harbour", "Instrumental") == "Harbour (Instrumental)"
    assert compared_title("Harbour", "Orchestral Version") == "Harbour (Orchestral Version)"
    assert compared_title("Harbour", "Live, 2011 Remaster") == "Harbour (Live) (2011 Remaster)"
    # Said already, or said of songs beside the album's own.
    assert compared_title("Harbour (Live)", "Live") == "Harbour (Live)"
    for beside in ("Live Bonus Disc", "Album + Instrumentals", "with Demo Tracks", "Vocal and Instrumental"):
        assert compared_title("Harbour", beside) == "Harbour"
    assert compared_title("Harbour", "Deluxe Edition with Live Bonus Disc") == \
        title_with_edition("Harbour", "Deluxe Edition with Live Bonus Disc")
    assert compared_title("Harbour", "Japan") == compared_title("Harbour", None) == "Harbour"
    # An album's folder is not named after it.
    assert title_with_edition("Harbour", "Live") == "Harbour"


def test_an_edition_written_bare_leaves_only_a_title_known_without_it():
    assert split_edition("Quiet Harbour 2011 Remaster", known="Quiet Harbour") == ("Quiet Harbour", "2011 Remaster")
    assert split_edition("Quiet Harbour Super Deluxe Edition", known="quiet harbour") == ("Quiet Harbour", "Super Deluxe Edition")
    assert split_edition("Happy Anniversary", known="Quiet Harbour") == ("Happy Anniversary", "")


def test_an_edition_tag_is_added_to_and_never_replaced():
    assert with_edition("", "Deluxe Edition") == with_edition(None, "Deluxe Edition") == "Deluxe Edition"
    assert with_edition("deluxe edition", "Deluxe Edition") == "deluxe edition"
    assert with_edition("2011 Remaster", "Deluxe Edition") == "2011 Remaster, Deluxe Edition"
    # What the tag says already, in other words, is not added again; what it does not say is.
    for tag, edition in (("2011 Remaster", "Remastered"), ("Deluxe", "Deluxe Edition"), ("Remastered 2011", "2011 Remaster")):
        assert with_edition(tag, edition) == tag
    assert with_edition("2011 Remaster", "Remastered, Deluxe") == "2011 Remaster, Deluxe"
    assert with_edition("Remastered", "2011 Remaster") == "Remastered, 2011 Remaster"
    # A shorter word inside a longer one is no word of its own.
    assert with_edition("Unlimited", "Limited") == "Unlimited, Limited"


@pytest.mark.parametrize("title, plain, edition", [
    ("Harbour (Live, 2011 Remaster)", "Harbour (Live)", "2011 Remaster"), ("Harbour (Live Deluxe Edition)", "Harbour (Live)", "Deluxe Edition"),
    ("Harbour (Part 2, Deluxe)", "Harbour (Part 2)", "Deluxe"), ("Harbour (Disc 1, Remastered)", "Harbour (Disc 1)", "Remastered"),
    ("Harbour (Expanded Edition) [Disc 2]", "Harbour [Disc 2]", "Expanded Edition"), ("Harbour (1995 Limited, Japan)", "Harbour", "1995 Limited, Japan"),
    ("Harbour (Deluxe Live Edition)", "Harbour (Deluxe Live Edition)", ""), ("(Deluxe)", "(Deluxe)", ""), ("Happy Anniversary", "Happy Anniversary", ""),
    ("Harbour (Live)", "Harbour (Live)", ""), (None, "", "")])
def test_an_edition_is_told_apart_from_the_rest_of_a_title(title, plain, edition):
    assert split_edition(title) == (plain, edition)
