"""File-name evidence for albums whose tags are empty or placeholders: pure, deterministic parsing."""
import pytest

from music_app.services.filename_evidence import (
    comparable_title,
    is_placeholder,
    overlay_filename_evidence,
    title_missing,
    parse_album_folder,
    parse_file_name,
    title_candidates,
)


@pytest.mark.parametrize(("name", "disc", "number", "title", "artist"), [
    ("03 - Harbour Lights.mp3", None, 3, "Harbour Lights", None),
    ("03. Harbour Lights.mp3", None, 3, "Harbour Lights", None),
    ("03 Harbour Lights.mp3", None, 3, "Harbour Lights", None),
    ("03_Harbour_Lights.mp3", None, 3, "Harbour Lights", None),
    ("3 - Harbour Lights.flac", None, 3, "Harbour Lights", None),
    ("112 - Harbour Lights.mp3", None, 112, "Harbour Lights", None),
    ("Example Band - 03 - Harbour Lights.mp3", None, 3, "Harbour Lights", "Example Band"),
    ("CD1-03 Harbour Lights.mp3", 1, 3, "Harbour Lights", None),
    ("CD 2 - 03 - Harbour Lights.mp3", 2, 3, "Harbour Lights", None),
    ("Disc 2 - 05 - Evening Set.mp3", 2, 5, "Evening Set", None),
    ("1-03 Harbour Lights.mp3", 1, 3, "Harbour Lights", None),
    ("2-11 - Harbour Lights.mp3", 2, 11, "Harbour Lights", None),
    ("07 Пример песни.mp3", None, 7, "Пример песни", None),
    ("05 - Song (Live, 2004).mp3", None, 5, "Song (Live, 2004)", None),
    ("09 - 1999 Was a Year.mp3", None, 9, "1999 Was a Year", None),
])
def test_clear_file_names_give_number_and_title(name, disc, number, title, artist):
    assert parse_file_name(name) == {"disc": disc, "number": number, "title": title, "artist": artist}


@pytest.mark.parametrize("name", [
    "track1.mp3", "Track 03.mp3", "AUD-2003.mp3", "2003.mp3", "01.mp3", "01 - .mp3", "01 - 02.mp3",
    "07. Unknown.mp3", "01 - Untitled.mp3", "05 - Track 05.mp3", "Harbour Lights.mp3",
    "201-Harbour Lights.mp3",       # disc and track run together: not parsed (owner decision 2026-12-13)
    "0 - Harbour Lights.mp3", "250 - Harbour Lights.mp3", "", ".mp3",
])
def test_names_without_a_clear_pattern_give_nothing(name):
    assert parse_file_name(name) is None


def test_a_folder_artist_leading_the_title_is_dropped_from_the_title():
    assert parse_file_name("01 - Example Band - Harbour Lights.mp3", folder_artist="example band")["title"] == \
        "Harbour Lights"
    # Without that folder artist the title is kept whole; title_candidates offers the split.
    assert parse_file_name("01 - Other Act - Harbour Lights.mp3", folder_artist="Example Band")["title"] == \
        "Other Act - Harbour Lights"


def test_a_track_title_with_an_artist_is_tried_both_ways():
    assert title_candidates("Other Act - Harbour Lights") == (
        ("Other Act - Harbour Lights", None), ("Harbour Lights", "Other Act"))
    assert title_candidates("Harbour Lights") == (("Harbour Lights", None),)
    assert title_candidates("Rock - Paper - Scissors") == (
        ("Rock - Paper - Scissors", None), ("Paper - Scissors", "Rock"))


@pytest.mark.parametrize(("stored", "compared"), [
    ("Driving Home-www.example-torrent.com", "Driving Home"),
    ("Driving Home - www.example.ru", "Driving Home"),
    ("Driving Home (www.example.net)", "Driving Home"),
    ("Driving Home [example-music.org]", "Driving Home"),
    ("Driving Home", "Driving Home"),
    ("Mr. Brightside", "Mr. Brightside"),
    ("Song 2.0", "Song 2.0"),
])
def test_site_junk_is_stripped_only_for_comparison(stored, compared):
    assert comparable_title(stored) == compared
    parsed = parse_file_name(f"11 - {stored}.mp3")
    assert parsed["title"] == stored  # the stored value keeps the original


@pytest.mark.parametrize(("folder", "artist", "album", "year"), [
    ("Example Band - 1999 - Harbour Lights", "Example Band", "Harbour Lights", 1999),
    ("Example Band\\1999 - Harbour Lights", "Example Band", "Harbour Lights", 1999),
    ("Example Band\\[1999] Harbour Lights", "Example Band", "Harbour Lights", 1999),
    ("Example Band - Harbour Lights (2001)", "Example Band", "Harbour Lights", 2001),
    ("Example Band - Harbour Lights [2001]", "Example Band", "Harbour Lights", 2001),
    ("Example Band\\Harbour Lights (2001)", "Example Band", "Harbour Lights", 2001),
    ("Example Band\\Harbour Lights", "Example Band", "Harbour Lights", None),
    ("Example Band\\1999 - Harbour Lights\\CD2", "Example Band", "Harbour Lights", 1999),
    ("Example Band\\Harbour Lights\\Disc 1", "Example Band", "Harbour Lights", None),
    ("Music\\Harbour Lights", None, "Harbour Lights", None),
    ("Albums\\1999 - Harbour Lights", None, "Harbour Lights", 1999),
    ("Harbour Lights", None, "Harbour Lights", None),
    ("Example_Band - Harbour_Lights", "Example Band", "Harbour Lights", None),
    ("Unknown Album", None, None, None),
    ("CD1", None, None, None),
    ("", None, None, None),
    # Album and year without brackets: not parsed as a year (owner decision 2026-12-13).
    ("Example Band - Harbour Lights - 2016", "Example Band", "Harbour Lights - 2016", None),
])
def test_folder_names_give_an_artist_hint_album_and_year(folder, artist, album, year):
    assert parse_album_folder(folder) == {"artist_hint": artist, "album": album, "year": year}


def test_parsing_is_deterministic_and_pure():
    names = ["03 - Harbour Lights.mp3", "track1.mp3", "CD1-03 Harbour Lights.mp3"]
    assert [parse_file_name(name) for name in names] == [parse_file_name(name) for name in names]
    assert parse_album_folder("Example Band\\1999 - Harbour Lights") == \
        parse_album_folder("Example Band\\1999 - Harbour Lights")


@pytest.mark.parametrize(("field", "value", "placeholder"), [
    ("album", "", True), ("album", None, True), ("album", "  ", True), ("album", "Unknown Album", True),
    ("album", "unknown", True), ("album", "[Unknown Album]", True), ("album", "Untitled", True),
    ("album", "Harbour Lights", False), ("album", "Unknown Pleasures", False),
    ("artist", "Unknown Artist", True), ("artist", "[unknown]", True), ("artist", "", True),
    ("artist", "Example Band", False), ("artist", "Unknown Mortal Orchestra", False),
    ("title", "Track 01", True), ("title", "track1", True), ("title", "Untitled", True), ("title", "", True),
    ("title", "Audio Track 3", True), ("title", "Harbour Lights", False), ("title", "Untitled Song", False),
])
def test_placeholders(field, value, placeholder):
    assert is_placeholder(field, value) is placeholder


def _album(title="", year=None, tracks=(("Track 01", 1, 181), ("", 2, 182))):
    return {"id": 5, "title": title, "year": year,
            "tracks": [{"id": 100 + n, "title": t, "track_number": number, "disc_number": 1, "duration_seconds": s,
                        "artist": None} for n, (t, number, s) in enumerate(tracks)]}


def _evidence(**overrides):
    evidence = {"state": "parsed", "parsed_album": "Harbour Lights", "parsed_year": 1999, "artist_hint": "Example Band",
                "tracks": [{"track_id": 100, "disc": None, "number": 1, "title": "Harbour Lights", "artist": None},
                           {"track_id": 101, "disc": None, "number": 2, "title": "Evening Set-www.example.com",
                            "artist": None}]}
    return {**evidence, **overrides}


def test_the_overlay_fills_only_placeholder_fields_and_flags_them_derived():
    album = overlay_filename_evidence(_album(), _evidence())
    assert (album["title"], album["year"], album["derived"]) == ("Harbour Lights", 1999, ["title", "year"])
    assert [(t["title"], t["derived"]) for t in album["tracks"]] == [
        ("Harbour Lights", ["title"]), ("Evening Set", ["title"])]  # site junk stripped for comparison
    assert "artist_hint" not in album  # a folder artist is a search hint, never put in place of a tag


def test_the_overlay_never_replaces_a_real_tag():
    real = _album(title="Quiet Room", year=2004, tracks=(("Real Song", 1, 181), ("Track 02", 2, 182)))
    album = overlay_filename_evidence(real, _evidence())
    assert (album["title"], album["year"], album["derived"]) == ("Quiet Room", 2004, [])
    assert [(t["title"], t["derived"]) for t in album["tracks"]] == [("Real Song", []), ("Evening Set", ["title"])]


def test_without_usable_evidence_the_album_is_unchanged():
    assert overlay_filename_evidence(_album(), None) == {**_album(), "derived": []} | {
        "tracks": [{**t, "derived": []} for t in _album()["tracks"]]}
    unparsed = overlay_filename_evidence(_album(), _evidence(state="filename_unparsed", tracks=[]))
    assert [t["title"] for t in unparsed["tracks"]] == ["Track 01", ""]
    assert unparsed["title"] == "Harbour Lights"  # the folder still names the album


def test_a_shared_leading_artist_is_split_off_every_title():
    evidence = _evidence(tracks=[
        {"track_id": 100, "disc": None, "number": 1, "title": "Other Act - Harbour Lights", "artist": None},
        {"track_id": 101, "disc": None, "number": 2, "title": "Second Act - Evening Set", "artist": None}])
    album = overlay_filename_evidence(_album(), evidence)
    assert [(t["title"], t["artist"], t["derived"]) for t in album["tracks"]] == [
        ("Harbour Lights", "Other Act", ["title", "artist"]), ("Evening Set", "Second Act", ["title", "artist"])]
    # When only some titles carry a dash, the dash is part of those titles.
    evidence["tracks"][1]["title"] = "Evening Set"
    album = overlay_filename_evidence(_album(), evidence)
    assert [t["title"] for t in album["tracks"]] == ["Other Act - Harbour Lights", "Evening Set"]


def test_a_title_the_scanner_took_from_the_file_name_counts_as_missing():
    assert title_missing("01 - Harbour Lights", "01 - Harbour Lights.mp3")
    assert title_missing("track 01", "x.mp3") and title_missing("", "x.mp3")
    assert not title_missing("Harbour Lights", "01 - Harbour Lights.mp3")
    evidence = _evidence(tracks=[{"track_id": 100, "file_name": "01 - Harbour Lights.mp3", "disc": None, "number": 1,
                                  "title": "Harbour Lights", "artist": None}])
    album = overlay_filename_evidence(_album(tracks=(("01 - Harbour Lights", 1, 181),)), evidence)
    assert [(t["title"], t["derived"]) for t in album["tracks"]] == [("Harbour Lights", ["title"])]
