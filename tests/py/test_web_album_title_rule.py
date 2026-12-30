"""What a web page may change in a title or a name: the rules every source shares (``release_versions``, ``title_capitals``), and the
page's own in ``web_correction_source``. Invented albums."""
import pytest

from music_app.services.album_research_decision import BY_APP
from music_app.services.musicbrainz_corrections_postgres import compare_stored_album
from music_app.services.web_correction_source import held_back, web_remote

SONGS = ("Dawn Over Slate", "Harbor Lights", "Paper Lanterns", "Slate Wind", "Quiet Engine", "Winter Atlas")


def _compared(*, album=("Amber Cedar", "Amber Cedar"), song=None, artist=("Amberline", "Amberline"), listed=(), exceptions=None, cue=None, **changes):
    """An album compared with its page: each pair is (the tag, the page). ``song``: the first one's title."""
    own, given = song or (SONGS[0], SONGS[0])
    tracks = [{"track_id": n, "disc_number": 1, "track_number": n, "title": own if n == 1 else title, "artist": artist[0],
               "duration_seconds": 170 + 10 * n, "disc_subtitle": None, "cue": cue} for n, title in enumerate(SONGS, 1)]
    return compare_stored_album({
        "state": None, "web_page_url": "https://pages.example/amber", "title": album[0], "web_title": album[1], "artist_name": artist[0],
        "web_artist": artist[1], "pairs_wait": False, "tracks": tracks,
        "web_tracks": [{"disc": 1, "title": given if n == 1 else title, "length": (170 + 10 * n) * 1000} for n, title in enumerate(SONGS, 1)]
        + [{"disc": 1, "title": title, "length": length} for title, length in listed],
        "file_pairs": [{"local_track_id": n, "disc": 1, "number": n, "artist": None} for n in range(1, 7)], **changes}, exceptions)


def _told(**given):
    return [(row["proposed_value"], row["mode"]) for row in _compared(**given)["rows"] if row["field"] != "edition"]


def _edition(**given):
    """The edition proposed for the edition tag, once it has its title's mode; None for none."""
    rows = {row["field"]: row for row in _compared(**given)["rows"]}
    if "edition" in rows and "album" in rows:
        assert rows["edition"]["mode"] == rows["album"]["mode"], "one change with its title"
    return rows["edition"]["proposed_value"] if "edition" in rows else None


@pytest.mark.parametrize("current, proposed", [
    ("Amber Cedar", "Amber Cedar: The Harbour Tapes"), ("Amber Cedar (Bonus Edition)", "Amber Cedar"), ("CD 1", "Amber Cedar"), ("Old Tape", "Amber Cedar"),
    ("Amber Cedar", "Amber Cedar (Instrumental)"), ("amber cedar (live)", "Amber Cedar: Live at the Harbour"), 
    ("Alive in Amber", "Amber Cedar"), ("Delivered", "Amber Cedar"), ("Democracy", "Amber Cedar")])
def test_another_album_title_is_applied_with_a_certain_match_only(current, proposed):
    assert _told(album=(current, proposed)) == [(proposed, "auto")]
    assert _told(album=(current, proposed), pairs_wait=True) == [(proposed, "review")]
    kept = {("album", 0, 0, current, proposed): "removed_correction"}
    assert _told(album=(current, proposed), exceptions=kept) == [(proposed, "review")], "one the owner removed before stays a suggestion"


@pytest.mark.parametrize("current", ["Amber Cedar (Instrumental)", "Amber Cedar [Live]", "Amber Cedar - Demos", "Amber Cedar (Remixed)",
                                     "Amber Cedar (Concert)", "Amber Cedar (Karaoke Version)", "Amber Cedar (Radio Edit)", "Янтарный кедр (концерт)"])
def test_a_title_keeps_its_version_words_through_any_change(current):
    plain = "Янтарный кедр" if current.startswith("Я") else "Amber Cedar"
    assert _told(album=(current, plain)) == _told(song=(current, plain)) == []
    assert _told(album=(current.lower(), plain))[0][0].casefold() == current.casefold()


@pytest.mark.parametrize("current", ["Amber Cedar Acoustic", "LIVE Amber Cedar", "琥珀 ライブ", "Amber Cedar (Take 2)"])
def test_a_version_that_cannot_be_kept_beside_the_new_title_is_never_lost_unasked(current):
    assert all(mode == "review" for _title, mode in _told(album=(current, "Amber Cedar" if current.isascii() else "琥珀")))


@pytest.mark.parametrize("current, proposed", [
    ("Amber Cedar, Part 2", "Amber Cedar"), ("Amber Cedar Pt. II", "Amber Cedar"), ("Amber Cedar Vol. 3", "Amber Cedar"),
    ("Amber Cedar, Volume Three", "Amber Cedar"), ("Янтарный кедр. Часть 2", "Янтарный кедр"), ("Янтарный кедр, часть вторая", "Янтарный кедр"),
    ("Amber Cedar II", "Amber Cedar"), ("Amber Cedar 2", "Amber Cedar"), ("Amber Cedar, Part 2", "Amber Cedar, Part 3"), ("Amber Cedar, Part 2", "Disc One")])
def test_an_album_title_never_loses_its_part_number(current, proposed):
    assert _told(album=(current, proposed)) == []


@pytest.mark.parametrize("page", ["Amber Cedar - Single", "Amber Cedar - EP", "Amber Cedar (Single)", "Amber Cedar (feat. Mara Voss & Others)",
                                  "Amber Cedar (feat. Mara Voss) - Single", "Amber Cedar [ft. Mara Voss]", "Amber Cedar feat. Mara Voss", "Amber Cedar - Single (feat. Mara Voss)"])
def test_a_shops_words_and_guests_never_enter_an_album_title(page):
    assert _told(album=("Amber Cedar", page)) == [] and _told(album=("amber cedar", page)) == [("Amber Cedar", "auto")]
    assert _told(album=(page, page)) == _told(album=(page, "Amber Cedar")) == [], "and none is taken out of the tag for a page's sake"
    assert _told(album=("Amber Cedar", "The Single")) == [("The Single", "auto")]


def test_a_guest_the_files_artist_names_is_not_written_into_the_song_too():
    song = ("Harbor Dawn", "Harbor Dawn (feat. Mara Voss)")
    assert _told(song=song) == [(song[1], "review")]
    assert _told(song=song, artist=("Amberline & Mara Voss", "Amberline & Mara Voss")) == []


def test_capitals_follow_the_rule_of_the_titles_language():
    for field in ("album", "song"):
        assert _told(**{field: ("Янтарный кедр и гавань", "Янтарный Кедр И Гавань")}) == []
        assert _told(**{field: ("Янтарный Кедр", "Янтарный кедр")}) == [("Янтарный кедр", "review")]
        assert _told(**{field: ("the light of amber", "The Light Of Amber")}) == [("The Light of Amber", "auto")]
        assert _told(**{field: ("The Light of Amber", "THE LIGHT OF AMBER")}) == []
    assert _told(artist=("Amberline", "AMBERLINE")) == _told(artist=("Amberline", "AmberLine")) == [], "a page is no judge of a name's capitals"


def test_a_russian_title_with_capitals_only_the_page_has_waits():
    assert _told(album=("Янтарный кедр", "Янтарный Кедр И Гавань")) == [("Янтарный кедр И Гавань", "review")]
    assert _told(album=("Янтарный кедр", "Янтарный кедр и гавань")) == [("Янтарный кедр и гавань", "auto")]
    assert _told(album=("Песни Вороновой", "Песни Вороновой и друзей")) == [("Песни Вороновой и друзей", "auto")], "a name the tag writes too"


@pytest.mark.parametrize("current, page", [("Old Tape", "AMBER CEDAR"), ("Cafe Noir", "CAFÉ NOIR"), ("Colour Me", "COLOR ME")])
def test_a_title_the_page_prints_in_capitals_waits(current, page):
    [(_title, mode)] = _told(album=(current, page))
    assert mode == "review"


@pytest.mark.parametrize("title", ["Amber Cedar (2011 Remaster)", "Amber Cedar [Re-Mastered]", "Amber Cedar {Deluxe Edition}", "Amber Cedar - Limited Edition",
                                   "Amber Cedar (30th Anniversary)", "Amber Cedar Deluxe", "Янтарный кедр (ремастеринг)"])
def test_the_words_of_an_edition_leave_the_title_and_never_enter_it(title):
    plain = "Янтарный кедр" if title.startswith("Я") else "Amber Cedar"
    assert _told(album=(title, plain)) == [(plain, "auto")]
    assert _told(album=(plain, title)) == ([] if title != "Amber Cedar Deluxe" else [(title, "review")])


@pytest.mark.parametrize("current, page, proposed", [
    ("Amber Cedar (Deluxe Edition)", "Amber Cedar (Deluxe Edition)", "Amber Cedar"), ("amber cedar (deluxe)", "Amber Cedar [Deluxe Edition]", "Amber Cedar"),
    ("Amber Cedar (Live, 2011 Remaster)", "Amber Cedar (Live)", "Amber Cedar (Live)")])
def test_an_edition_leaves_the_title_though_both_the_tag_and_the_page_name_it(current, page, proposed):
    assert _told(album=(current, page)) == [(proposed, "auto")]


@pytest.mark.parametrize("current, page, edition", [
    ("Amber Cedar (Deluxe Edition)", "Amber Cedar", "Deluxe Edition"), ("Amber Cedar [2011 Remaster]", "Amber Cedar", "2011 Remaster"),
    ("Amber Cedar - Limited Edition", "Amber Cedar", "Limited Edition"), ("Amber Cedar 30th Anniversary Edition", "Amber Cedar", "30th Anniversary Edition"),
    ("Amber Cedar: Deluxe Edition", "Amber Cedar", "Deluxe Edition"), ("Amber Cedar (Deluxe) [Remastered]", "Amber Cedar (Deluxe)", "Deluxe, Remastered"),
    ("Amber Cedar (Live Deluxe Edition)", "Amber Cedar (Live)", "Deluxe Edition"),
    ("Amber Cedar (Part 2, Deluxe)", "Amber Cedar (Part 2)", "Deluxe"), ("Old Tape (Deluxe Edition)", "Amber Cedar", "Deluxe Edition"),
    ("Янтарный кедр (Юбилейное издание)", "Янтарный кедр", "Юбилейное издание"),
    ("Happy Anniversary", "Amber Cedar", None), ("amber cedar", "Amber Cedar", None), ("Old Tape", "Amber Cedar (Deluxe Edition)", None)])
def test_an_edition_the_title_leaves_out_moves_to_the_edition_tag_with_it(current, page, edition):
    for waits in (False, True):
        assert _edition(album=(current, page), pairs_wait=waits) == edition


def test_the_edition_tag_keeps_what_it_holds_and_takes_no_edition_twice():
    album = ("Amber Cedar (Deluxe Edition)", "Amber Cedar")
    assert _edition(album=album, edition="Remastered") == "Remastered, Deluxe Edition"
    assert _edition(album=album, edition="2011 deluxe edition") is None and _told(album=album, edition="2011 deluxe edition") == [("Amber Cedar", "auto")]
    assert _edition(album=("Amber Cedar", "Amber Cedar (Deluxe Edition)")) is None, "an edition only the page names is not proposed"
    removed = {("edition", 0, 0, "", "Deluxe Edition"): "removed_correction"}
    assert _edition(album=album, exceptions=removed) == "Deluxe Edition"
    assert _told(album=album, exceptions=removed) == [("Amber Cedar", "review")], "one the owner removed stays a suggestion, with its title"


def test_the_files_of_an_album_a_cue_sheet_plays_keep_the_edition_in_the_title():
    rows = _compared(album=("Amber Cedar (Deluxe Edition)", "Amber Cedar"), cue={"path": "a.cue"})["rows"]
    assert {row["field"]: row.get("shown_only") for row in rows} == {"album": True, "edition": True}, "shown in the app, written to no file"


def test_an_edition_waits_or_stays_with_its_title():
    assert _told(album=("Old Tape (Deluxe Edition)", "AMBER CEDAR")) == [("AMBER CEDAR", "review")], "the page prints it in capitals"
    assert _edition(album=("Old Tape (Deluxe Edition)", "AMBER CEDAR")) == "Deluxe Edition"
    title = _row("album_title", "album", "Amber Cedar EP (Deluxe Edition)", "Amber Cedar", mode="auto")
    edition = _row("edition_suffix", "edition", "", "Deluxe Edition", mode="auto")
    assert _modes([title, edition], page={"lists_more": True}) == ["review", "review"]
    assert _modes([{**title, "kind": "spacing"}, edition]) == [], "a page's spacing alone changes no title, so its edition stays in it"
    assert _modes([edition]) == ["auto"], "one no title names is a change of its own"


def test_a_title_that_would_lose_an_edition_it_cannot_be_cut_from_waits():
    assert _told(album=("Amber Cedar (Deluxe Live Edition)", "Amber Cedar (Live)")) == [("Amber Cedar (Live)", "review")]


def test_a_pages_other_change_is_applied_without_its_edition():
    assert _told(album=("Amber Cedar", "Amber Cedar: The Harbour Tapes (Deluxe Edition)")) == [("Amber Cedar: The Harbour Tapes", "auto")]
    assert _told(album=("amber cedar", "Amber Cedar [Deluxe Edition]")) == [("Amber Cedar", "auto")]
    assert _told(album=("Amber Cedar", "Amber Cedar (Live, Deluxe Edition)")) == [("Amber Cedar (Live)", "auto")]
    assert _told(album=("Amber Cedar", "Amber Cedar (Deluxe Live Edition)")) == [("Amber Cedar (Deluxe Live Edition)", "review")], "one phrase"
    kept = {("album", 0, 0, "Amber Cedar", "Amber Cedar: Tapes"): "removed_correction"}
    assert _told(album=("Amber Cedar", "Amber Cedar: Tapes (Deluxe)"), exceptions=kept) == [("Amber Cedar: Tapes", "review")]


@pytest.mark.parametrize("field, current, proposed", [("song", "Café Noir", "Cafe Noir"), ("album", "Café Noir", "cafe noir"), ("artist", "Björn Åker", "Bjorn Aker"),
                                                      ("song", "Ещё не вечер", "Еще не вечер")])
def test_no_tag_loses_an_accent_and_a_missing_one_is_suggested(field, current, proposed):
    assert _told(**{field: (current, proposed)}) == []
    assert _told(**{field: (proposed if field != "album" else "Cafe Noir", current)}) == [(current, "review")]


def test_a_title_keeps_its_accents_through_any_other_change():
    assert _told(album=("Café Nuar", "Cafe Noir")) == [("Café Noir", "review")]


@pytest.mark.parametrize("proposed", ["Harbor Dawn (Live)", "Harbor Dawn [Acoustic Demo]", "Harbor Dawn (Remix)", "Harbor Dawn (Instrumental)", "Harbor Dawn - Live"])
def test_a_songs_version_is_added_unless_the_page_has_the_same_song_without_it(proposed):
    song = ("Harbor Dawn", proposed)
    assert _told(song=song) == [(proposed, "auto")]
    assert _told(song=song, listed=[("Harbor Dawn", 180_000)]) != [(proposed, "auto")]
    assert _told(song=song, pairs_wait=True) == [(proposed, "review")]
    assert _told(song=song, exceptions={("title", 1, 1, *song): "removed_correction"}) == [(proposed, "review")]


def test_a_songs_version_is_added_only_at_its_length_and_an_instrumental_never_beside_the_song_itself():
    song = ("Harbor Dawn", "Harbor Dawn (Live)")
    assert _told(song=song, listed=[("Harbor Dawn", 400_000)]) == [(song[1], "auto")], "the page's plain song is another recording"
    for length in (None, 260_000):
        page = [{"disc": 1, "title": song[1] if n == 1 else title, "length": length if n == 1 else (170 + 10 * n) * 1000} for n, title in enumerate(SONGS, 1)]
        assert all(mode == "review" for _title, mode in _told(song=song, web_tracks=page))
    assert all(mode == "review" for _title, mode in _told(song=("Harbor Dawn", "Harbor Dawn (Instrumental)"), listed=[("Harbor Dawn", 400_000)]))


@pytest.mark.parametrize("proposed", ["Harbor Dawn (Bonus Track)", "Harbor Dawn (Live, 2011 Remaster)", "Harbor Dawn (Karaoke)", "Harbor Dawn (En Vivo)",
                                      "Harbor Dawn (Radio Edit)", "Harbor Dawn (Extended)", "Harbor Dawn (Session)"])
def test_other_words_beside_a_song_are_never_added_unasked(proposed):
    assert all(mode == "review" for _title, mode in _told(song=("Harbor Dawn", proposed)))


def _row(kind, field, current="", proposed="", mode="review"):
    return {"kind": kind, "field": field, "disc_number": 0, "track_number": 0, "current_value": current, "proposed_value": proposed, "mode": mode}


def _modes(rows, **given):
    return [row["mode"] for row in held_back({"rows": rows, "review_whole": False}, **{"whole": False, **given})["rows"]]


def test_the_original_year_is_applied_beside_a_page_whatever_else_waits():
    year = _row("original_year", "year", "2001", "1999", mode="auto")
    assert _modes([year]) == _modes([year], whole=True) == ["auto"]


def test_the_year_a_page_names_is_never_proposed():
    page = {"title": "Amber Cedar", "artist": "Mara Voss", "release_year": 2011, "date": "2011-05-02", "file_pairs": [],
            "tracks": [{"disc": 1, "title": "Dawn", "length": 200_000}]}
    assert "2011" not in str(web_remote(page))


def test_a_longer_edition_gives_numbers_and_never_a_title():
    assert _modes([_row("album_title", "album", "Amber Cedar", "Amber Cedar Deluxe"), _row("disc_track_number", "track_number")], decided_by=BY_APP) == ["review"]
