"""File-name evidence for albums whose tags are empty or placeholders: pure, deterministic parsing."""
import pytest

from music_app.services.filename_evidence import (
    comparable_title,
    identify_by_disc_toc,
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
    ("(03) - Harbour Lights.mp3", None, 3, "Harbour Lights", None),
    ("[11] Harbour Lights.mp3", None, 11, "Harbour Lights", None),
])
def test_clear_file_names_give_number_and_title(name, disc, number, title, artist):
    assert parse_file_name(name) == {"disc": disc, "number": number, "title": title, "artist": artist}


@pytest.mark.parametrize("name", [
    "AUD-2003.mp3", "DSC_0001.mp3", "2003.mp3", "Untitled.mp3", "A1. Untitled.mp3",
    "201-Harbour Lights.mp3",       # disc and track run together: not parsed
    "0 - Harbour Lights.mp3", "250 - Harbour Lights.mp3", "", ".mp3",
])
def test_names_without_a_number_or_a_title_give_nothing(name):
    assert parse_file_name(name) is None


@pytest.mark.parametrize(("name", "number"), [
    ("track1.mp3", 1), ("Track 03.mp3", 3), ("01.mp3", 1), ("01 - .mp3", 1), ("01 - 02.mp3", 1),
    ("07. Unknown.mp3", 7), ("01 - Untitled.mp3", 1), ("05 - Track 05.mp3", 5), ("01. Track01.mp3", 1),
    ("10. Example Band - Track3.mp3", 10), ("08. Example Band - Untitled.mp3", 8),
])
def test_a_placeholder_title_is_unknown_for_that_file_only_and_its_number_still_counts(name, number):
    assert parse_file_name(name) == {"disc": None, "number": number, "title": None, "artist": None}


@pytest.mark.parametrize(("name", "title"), [
    # A name without a number is still a title.
    ("Harbour Lights.mp3", "Harbour Lights"),
    ("Пример песни.mp3", "Пример песни"),
    ("Harbour Lights (bonus).flac", "Harbour Lights (bonus)"),
    ("A1. Harbour Lights.mp3", "Harbour Lights"),
    ("B2 - Evening Set.mp3", "Evening Set"),
])
def test_a_name_without_a_track_number_is_a_title_candidate(name, title):
    assert parse_file_name(name) == {"disc": None, "number": None, "title": title, "artist": None}


def test_a_folder_artist_leading_a_numberless_name_is_dropped_too():
    assert parse_file_name("Example Band - Harbour Lights.mp3", folder_artist="Example Band")["title"] == \
        "Harbour Lights"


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
    # An em dash separates as a hyphen does; the collection folder above is not the artist.
    ("New 2\\Example Band — 1999 — Harbour Lights", "Example Band", "Harbour Lights", 1999),
    ("Example Band — Harbour Lights", "Example Band", "Harbour Lights", None),
    ("New 2\\Harbour Lights", None, "Harbour Lights", None),
    ("New 2025\\2025 - Example Band - Harbour Lights", "Example Band", "Harbour Lights", 2025),
    ("Example Band\\2025 - Example Band - Harbour Lights", "Example Band", "Harbour Lights", 2025),
    # The folder's own artist wins: "Harbour Lights - Live" is then the album.
    ("Example Band\\2025 - Harbour Lights - Live", "Example Band", "Harbour Lights - Live", 2025),
    ("Example Band\\2008a - Demo", "Example Band", "Demo", 2008),
    ("Example Band\\1999 - Harbour Lights\\CD1_320", "Example Band", "Harbour Lights", 1999),
    ("Example Band\\Harbour Lights\\CD_192", "Example Band", "Harbour Lights", None),
    ("2011 - Example Band - 2011 - Harbour Lights", "Example Band", "Harbour Lights", 2011),
    ("!World 2018\\Harbour Lights", None, "Harbour Lights", None),
    ("Example Band - Discography\\Harbour Lights", None, "Harbour Lights", None),
    ("Unknown Album", None, None, None),
    ("CD1", None, None, None),
    ("", None, None, None),
    # Album and year without brackets: not parsed as a year.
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
    ("album", "Álbum desconocido (15/03/2008 9:40:44)", True), ("album", "Unknown Album (3/15/2008 9:40:44 AM)", True),
    ("album", "Album inconnu", True), ("album", "Unbekanntes Album", True), ("album", "Неизвестный альбом", True),
    ("album", "Unknown Album (Deluxe Edition)", False), ("album", "Álbum desconocido y otros cuentos", False),
    ("artist", "Artista desconocido", True), ("artist", "Unbekannter Künstler", True),
    ("artist", "Неизвестный исполнитель", True), ("title", "Pista 9", True), ("title", "Faixa 02", True),
    ("title", "Дорожка 3", True), ("title", "Pista", False), ("title", "Pista de baile", False),
    ("title", "[29]", True), ("title", "29", False), ("title", "Harbour [29]", False), ("title", "[Untold]", False),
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


def test_a_file_whose_title_is_unknown_still_gives_its_number_and_the_others_keep_their_titles():
    evidence = _evidence(tracks=[
        {"track_id": 100, "disc": None, "number": 1, "title": "Harbour Lights", "artist": None},
        {"track_id": 101, "disc": None, "number": 2, "title": None, "artist": None}])
    album = overlay_filename_evidence(_album(tracks=(("Track 01", None, 181), ("Untitled", None, 182))), evidence)
    assert [(t["title"], t["track_number"], t["derived"]) for t in album["tracks"]] == [
        ("Harbour Lights", 1, ["title", "track_number"]), ("Untitled", 2, ["track_number"])]


def _placeholder_album(seconds=(181.4, 240.2, 199.0, 305.7, 222.1), title="Unknown Album"):
    return {"id": 7, "title": title, "year": None, "derived": [],
            "tracks": [{"id": 200 + n, "title": f"Track {n:02d}", "track_number": n, "disc_number": 1,
                        "duration_seconds": s, "artist": None, "derived": []}
                       for n, s in enumerate(seconds, start=1)]}


def _toc_release(mbid, seconds, *, title="Harbour Lights", offset=0.0, titles=None):
    return {"id": mbid, "title": title, "media": [{"position": 1, "tracks": [
        {"position": n, "title": (titles or {}).get(n, f"Song {n}"), "length": int((s + offset) * 1000)}
        for n, s in enumerate(seconds, start=1)]}]}


class TocClient:
    def __init__(self, releases, classification="complete"):
        self.releases, self.classification, self.asked = releases, classification, []

    def lookup_disc_toc(self, seconds):
        self.asked.append(list(seconds))
        return {"classification": self.classification, "releases": self.releases}


RELEASE_A = "00000000-0000-4000-8000-00000000d001"
RELEASE_B = "00000000-0000-4000-8000-00000000d002"


def test_lengths_alone_name_an_album_whose_names_are_all_placeholders():
    album = _placeholder_album()
    client = TocClient([_toc_release(RELEASE_A, [t["duration_seconds"] for t in album["tracks"]], offset=2.5)])
    named = identify_by_disc_toc(album, client)
    assert client.asked == [[181.4, 240.2, 199.0, 305.7, 222.1]]
    assert [(t["title"], t["derived"]) for t in named["tracks"]] == [(f"Song {n}", ["title"]) for n in range(1, 6)]
    assert (named["title"], named["derived"]) == ("Harbour Lights", ["title"])


def test_editions_of_one_tracklist_agree_and_a_different_tracklist_leaves_the_album_undecided():
    album = _placeholder_album()
    seconds = [t["duration_seconds"] for t in album["tracks"]]
    same = TocClient([_toc_release(RELEASE_A, seconds), _toc_release(RELEASE_B, seconds, offset=1)])
    assert identify_by_disc_toc(album, same)["tracks"][0]["title"] == "Song 1"
    differ = TocClient([_toc_release(RELEASE_A, seconds), _toc_release(RELEASE_B, seconds, titles={2: "Other"})])
    assert identify_by_disc_toc(album, differ) == album


@pytest.mark.parametrize("case", ["four_tracks", "count_differs", "length_off", "no_hit", "unavailable"])
def test_a_weak_toc_hit_leaves_the_album_undecided(case):
    seconds = (181.4, 240.2, 199.0, 305.7, 222.1)
    album = _placeholder_album(seconds[:4] if case == "four_tracks" else seconds)
    hit = {"four_tracks": seconds[:4], "count_differs": (*seconds, 100.0), "length_off": seconds}.get(case, seconds)
    releases = [] if case == "no_hit" else [_toc_release(RELEASE_A, hit, offset=3.5 if case == "length_off" else 0)]
    client = TocClient(releases, "provider_unavailable" if case == "unavailable" else "complete")
    assert identify_by_disc_toc(album, client) == album


def test_lengths_are_not_asked_about_when_any_name_is_usable_or_the_order_is_unknown():
    named = _placeholder_album()
    named["tracks"][2]["title"] = "Evening Set"
    unordered = _placeholder_album()
    unordered["tracks"][3]["track_number"] = None
    client = TocClient([])
    for album in (named, unordered):
        assert identify_by_disc_toc(album, client) == album
    assert client.asked == []


def test_a_release_listing_placeholder_titles_itself_still_names_the_album():
    album = _placeholder_album()
    seconds = [t["duration_seconds"] for t in album["tracks"]]
    client = TocClient([_toc_release(RELEASE_A, seconds, titles={n: f"Track{n:02d}" for n in range(1, 5)})])
    named = identify_by_disc_toc(album, client)
    assert [t["title"] for t in named["tracks"]] == ["Track 01", "Track 02", "Track 03", "Track 04", "Song 5"]
    assert named["title"] == "Harbour Lights"
