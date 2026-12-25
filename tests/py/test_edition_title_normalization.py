from __future__ import annotations

import pytest

from music_app.services.edition_title_normalization import (
    match_official_edition_title,
    parse_edition_title,
    reviewable_edition_title,
    split_edition,
    with_edition,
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
])
def test_an_edition_leaves_the_title_and_what_names_a_recording_stays(title, plain, edition):
    assert split_edition(title) == (plain, edition)


@pytest.mark.parametrize("title", [
    "Quiet Harbour", "Quiet Harbour (Live)", "Quiet Harbour (Remix)", "Quiet Harbour (Demos)", "Quiet Harbour (Acoustic)",
    "Quiet Harbour, Part 2", "Quiet Harbour (Vol. 3)", "Happy Anniversary", "Quiet Harbour - Anniversary",
    "Quiet Harbour (Deluxe Live Edition)", "Quiet Harbour (10th Anniversary Concert)", "Songs (For Our Anniversary)",
    "Quiet Harbour (Deluxe Soundtrack Edition)", "Unlimited", "(Deluxe Edition)", "Deluxe", "Quiet Harbour Deluxe", "", None,
])
def test_a_title_that_names_no_edition_apart_is_whole(title):
    assert split_edition(title) == (title or "", "")


def test_an_edition_written_bare_leaves_only_a_title_known_without_it():
    assert split_edition("Quiet Harbour 2011 Remaster", known="Quiet Harbour") == ("Quiet Harbour", "2011 Remaster")
    assert split_edition("Quiet Harbour Super Deluxe Edition", known="quiet harbour") == ("Quiet Harbour", "Super Deluxe Edition")
    assert split_edition("Happy Anniversary", known="Quiet Harbour") == ("Happy Anniversary", "")


def test_an_edition_tag_is_added_to_and_never_replaced():
    assert with_edition("", "Deluxe Edition") == with_edition(None, "Deluxe Edition") == "Deluxe Edition"
    assert with_edition("deluxe edition", "Deluxe Edition") == "deluxe edition"
    assert with_edition("2011 Remaster", "Deluxe Edition") == "2011 Remaster, Deluxe Edition"
    # A shorter word inside a longer one is no word of its own.
    assert with_edition("Unlimited", "Limited") == "Unlimited, Limited"
