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
    assert _titled("Harbor Extras", label, release="Lantern Gate") == "Lantern Gate"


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
])
def test_an_album_that_names_its_disc_or_something_else_takes_the_discs_title(title, disc_title):
    # The title as it stands may differ from the disc's by capitals alone, which its language settles.
    assert _titled(title, disc_title, release="Lantern Gate").casefold() == disc_title.casefold()


def test_a_titled_disc_of_a_release_the_album_is_all_of_or_shares_changes_no_title():
    assert _titled("Lantern Gate", "bonus disc", release="Lantern Gate", siblings=True) == "Lantern Gate"
