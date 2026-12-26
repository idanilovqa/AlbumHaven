"""The album title of an album that is one disc of a larger release: the disc's own title or the release's."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_correction_kinds import compare_album


def _rows(title, disc_title, *, release="Lantern Gate and Other Small Songs", group=None, position=2, edition="", siblings=False):
    media = [{"position": 1, "title": "", "tracks": []}, {"position": 2, "title": "", "tracks": []}]
    media[position - 1]["title"] = disc_title
    rows = compare_album({"title": title, "artist_name": "Ada North", "release_title": release, "edition": edition,
                          "release_group_title": group or release, "media": media, "disc_position": position,
                          "other_discs_local": siblings, "tracks": [], "pairing": None})["rows"]
    return {row["field"]: row["proposed_value"] for row in rows if row["field"] in ("album", "edition")}


def _titled(title, disc_title, **options):
    return _rows(title, disc_title, **options).get("album", title)


@pytest.mark.parametrize(("title", "disc_title", "release"), [
    ("Lantern Gate and Other Small Songs", "bonus disc", "Lantern Gate and Other Small Songs"),
    ("Lantern Gate & Other Small Songs", "Night Ferry", "Lantern Gate and Other Small Songs"),
    ("Harbor on the Run", "bonus audio", "Harbor on the Run"),
    ("Amberthorn", "Bonus Disc (instrumental CD)", "Amberthorn"),
    ("The Quiet Poetry", "Bonus CD Version 1995", "The Quiet Poetry"),
    ("Quiet Poetry", "Quiet Poetry (Bonus CD Version 1995)", "Quiet Poetry"),
    ("Harbor Tide", "Night Ferry", "Harbor Tide"),
    ("Harbor Tide (Svenska)", "Swedish", "Harbor Tide"),
])
def test_an_album_titled_as_the_release_keeps_that_title_whatever_its_disc_is_called(title, disc_title, release):
    assert _titled(title, disc_title, release=release) in (title, release)


def test_edition_and_disc_words_beside_the_releases_title_do_not_make_it_another_title():
    assert _rows("Catch a Tide [Deluxe Edition] (Disc 2)", "the released album (Harbor HBR 9241)",
                 release="Catch a Tide") == {"album": "Catch a Tide", "edition": "Deluxe Edition"}
    assert _titled("Catch a Tide (Disc 2)", "Night Ferry", release="Catch a Tide") == "Catch a Tide"


@pytest.mark.parametrize("label", [
    "bonus disc", "Bonus CD", "bonus audio", "Bonus Audio Disc", "the released album (Harbor HBR 9241)", "HBR 9241", "Original Album",
    "Bonus CD Version 1995", "The Original 1971 Stereo Mix", "Remixes", "Instrumentals", "Album Tracks", "2",
    "Бонус-диск"])
def test_a_label_of_a_disc_is_never_an_album_title(label):
    assert _titled("Lantern Gate (Bonus Disc)", label, release="Lantern Gate") == "Lantern Gate"
    # Nor does the release's title replace a name of the disc's own.
    assert _titled("Harbor Extras", label, release="Lantern Gate") == "Harbor Extras"


@pytest.mark.parametrize(("title", "disc_title"), [
    ("Valley of Tides", "Valley of Tides"),  # The local title is the disc's already.
    ("CD 2", "Live at the Old Mill"),
    ("CD 2 - Live at the Old Mill", "Live at the Old Mill"),
    ("Lantern Gate CD2 - Live at the Old Mill", "Live at the Old Mill"),
    ("Lantern Gate: Night Ferry", "Night Ferry"),
    ("Lantern Gate - Disc 2 (Night Ferry)", "Night Ferry"),
    ("valley of tides", "Valley of Tides"),
    ("B-sides", "B-Sides"),
    ("Remixes", "Remixes"),  # A label, but the album's own title.
    ("Catch the Ferry", "2150"),
    ("Lantern Gate and the Quiet Sea", "Lantern Gate and the Quiet Sea 2011 Mix"),
    ("Lantern Gate - Cd2 - Live In Porto", "Live in Porto 12/03/2010"),
])
def test_an_album_that_names_its_disc_or_something_else_takes_the_discs_title(title, disc_title):
    # The title as it stands may differ from the disc's by capitals alone, which its language settles.
    assert _titled(title, disc_title, release="Lantern Gate").casefold() == disc_title.casefold()


def test_a_titled_disc_of_a_release_the_album_is_all_of_or_shares_changes_no_title():
    assert _titled("Lantern Gate", "bonus disc", release="Lantern Gate", siblings=True) == "Lantern Gate"


@pytest.mark.parametrize(("title", "release"), [
    ("Nightferry", "Lightferry"),  # One letter apart, and another word.
    ("Lantern Night", "Lantern Light"),
    ("73*", "The Undoing of Quiet Plans"),
    ("Bonus EP", "Quiet Running"),
    ("Bonus CD (Singles)", "Тихая гавань"),
    ("Bonus CD", "夜の港"),
    ("Storms", "Stillwater"),
    ("The Imaginary Ferry Project", "Porto Volante"),
    ("The Harbor Tapes", "Harbor"),
    ("Lantern Gate: Night Ferry", "Lantern Gate"),
    ("Sail 1992: Harbor Suite", "Sail 1992: Return of the Ferry"),
])
@pytest.mark.parametrize("siblings", [False, True])
def test_a_name_of_its_own_stays_where_musicbrainz_does_not_name_the_disc(title, release, siblings):
    assert _titled(title, "", release=release, siblings=siblings) == title


@pytest.mark.parametrize(("title", "release"), [
    ("The Heron And The Lamp", "The Heron & the Lamp"),
    ("Honky Chalet", "Honky Châlet"),
    ("Тихая гaвань", "Тихая гавань"),  # A Latin letter in a Russian word.
    ("Mishmeret", "משמרת"),
    ("Moonrise 2003-2005 Single Collection", "ムーンライズ 2003-2005 シングル・コレクション"),
    ("Those who wander ... (Disc 1)", "Those Who Wander in the Quiet Lanes of the Harbor Shall Return"),
    ("F O R D", "Find Our Road Down (F O R D)"),
    ("Sailin' the Harbor Brown - CD1", "Sailin’ the Harbor Brown (Heron Live ’90‐’98)"),
    ("Sailin' the Harbor Brown", "Sailin’ the Harbor Brown: Heron Live ’90–’98"),
    ("Composer: The Winter Ferry Op.71 (CD1)", "The Winter Ferry op. 71"),
    ("Harbor Lantrens", "Harbor Lanterns"),
    ("Harbour Lantern", "Harbour Lanterns"),
    ("CD 2", "Lantern Gate"),
    ("Unknown Album", "Lantern Gate"),
])
def test_the_releases_title_still_corrects_the_tag_of_its_unnamed_disc(title, release):
    assert _titled(title, "", release=release) == release


def test_an_album_keeping_its_own_name_still_takes_the_year_the_artist_and_the_edition_it_names():
    rows = compare_album({"title": "Nightferry (Deluxe Edition)", "artist_name": "Ada Nort", "release_title": "Lightferry",
                          "release_group_title": "Lightferry", "release_credit": "Ada North", "edition": "",
                          "media": [{"position": 1, "title": "", "tracks": []}, {"position": 2, "title": "", "tracks": []}],
                          "disc_position": 2, "tracks": [], "pairing": None,
                          "proposals": [{"field": "year", "disc_number": 0, "track_number": 0, "current_value": "2022",
                                         "proposed_value": "2021", "kind": "original_year", "extra": False}]})["rows"]
    assert {row["field"]: row["proposed_value"] for row in rows} == {
        "album": "Nightferry", "edition": "Deluxe Edition", "album_artist": "Ada North", "year": "2021"}


def _whole(title, release, group):
    rows = compare_album({"title": title, "artist_name": "Ada North", "release_title": release, "edition": "",
                          "release_group_title": group, "media": [{"position": 1, "title": "", "tracks": []}],
                          "tracks": [], "pairing": None})["rows"]
    return {row["field"]: row["proposed_value"] for row in rows if row["field"] in ("album", "edition")}


@pytest.mark.parametrize(("brackets", "edition"), [
    ("[Bonus Tracks]", "Bonus Tracks"),
    ("(Bonus CD Version 1995)", "Bonus CD Version 1995"),
    ("(digipack with bonus)", "digipack with bonus"),
    ("(tour edition)", "tour edition"),
    ("(USA 2009 Touredition)", "USA 2009 Touredition"),
    ("(special edition)", "special edition"),
    ("(Deluxe)", "Deluxe"),
    ("(Remastered 2009)", "Remastered 2009"),
    ("(disc 2)", None),
    ("[CD 1]", None),
])
def test_edition_words_only_the_release_adds_go_to_the_edition_and_not_the_title(brackets, edition):
    assert _whole("Quiet Harbor", f"Quiet Harbor {brackets}", "Quiet Harbor") == (
        {"edition": edition} if edition else {})


@pytest.mark.parametrize("brackets", [
    "(Instrumental)", "(live)", "(Demo)", "(acoustic)", "(Remix)", "(1982 original London cast)", "(Bonus Live Tracks)",
    "(Original Motion Picture Soundtrack)", "(Expanded Score)", "(extended version)", "(abridged version)",
    "(Original Version)", "(Version 2)", "(Ferryman)", "(Vol. 2)", "(bonus disc: Night Ferry)", "(rewired)"])
def test_words_saying_which_recording_it_is_or_another_name_are_never_taken_for_an_edition(brackets):
    plain = _whole("Quiet Harbor", f"Quiet Harbor {brackets}", "Quiet Harbor")
    assert "edition" not in plain and plain.get("album", f"Quiet Harbor {brackets}") == f"Quiet Harbor {brackets}"


def test_edition_words_the_group_or_the_tag_has_too_stay_as_they_are():
    assert _whole("Quiet Harbor", "Quiet Harbor (Bonus Tracks)", "Quiet Harbor (Bonus Tracks)") == {
        "album": "Quiet Harbor (Bonus Tracks)"}
    assert _whole("Quiet Harbor (Bonus Tracks)", "Quiet Harbor (Bonus Tracks)", "Quiet Harbor") == {}


@pytest.mark.parametrize("disc_title", ["", "Quiet Harbor and the Sea 2011 Mix", "bonus disc"])
def test_one_disc_titled_as_the_release_group_keeps_the_groups_title(disc_title):
    # A box named shorter or otherwise than its group: its title would cut the tag's.
    assert _titled("Quiet Harbor And The Sea", disc_title, release="Quiet Harbor",
                   group="Quiet Harbor and the Sea").casefold() == "quiet harbor and the sea"
