"""An album compared with the web page its answer names: the Edits Queue's own kinds, modes and guards, source "web"."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

TITLES = ("Dawn Over Slate", "Harbor Lights", "Paper Lanterns", "The Long Field", "Quiet Engine", "Winter Atlas")
PAGE = "https://pages.example/amber-cedar"


def _file(number, title, *, track_id=None, at=None, disc=1, artist="Amberline"):
    return {"track_id": track_id or number, "disc_number": disc, "track_number": number if at is None else at, "title": title,
            "artist": artist, "duration_seconds": 200, "disc_subtitle": None}


def _pair(track_id, number, *, disc=1, artist=None):
    return {"local_track_id": track_id, "disc": disc, "number": number, "artist": artist}


def _row(files, pairs, *, titles=TITLES, waits=False, **changes):
    return {"state": None, "web_page_url": PAGE, "web_title": "Amber Cedar", "web_artist": "Amberline", "pairs_wait": waits,
            "web_tracks": [{"disc": 1, "title": title, "length": 200_000} for title in titles], "file_pairs": pairs, "tracks": files,
            "title": "Amber Cedar", "artist_name": "Amberline", **changes}


def _compared(*args, **changes):
    return compare_stored_album(_row(*args, **changes))


def _told(compared):
    return [(row["field"], row["proposed_value"], row["mode"], row["source"]) for row in compared["rows"]]


FILES = [_file(n, title) for n, title in enumerate(TITLES, 1)]
PAIRS = [_pair(n, n) for n in range(1, 7)]


def test_files_that_say_what_the_page_says_need_no_change():
    compared = _compared(FILES, PAIRS)

    assert compared["rows"] == [] and not compared["review_whole"] and compared["remote_update_reasons"] == []


def test_a_real_difference_follows_the_rules_of_every_other_source_and_names_its_own():
    files = [_file(1, "dawn over slate"), _file(2, "Harbour Lamps"), *FILES[2:]]

    assert _told(_compared(files, PAIRS)) == [("title", "Dawn Over Slate", "auto", "web"), ("title", "Harbor Lights", "review", "web")]


@pytest.mark.parametrize("tag, page, mode", [
    # Either may hold the slip.
    ("Lantern on an Iland", "Lantern on an Island", "review"), ("Lantern on an Island", "Lantern on an Iland", "review"), ("Еще не вечер", "Ещё не вечер", "review"),
    ("Harbor of Light", "Harbor Of Light", None), ("Harbor Of Light", "Harbor of Light", "review"), ("What ever", "What-ever", "review"),
    # Another way to write the same.
    ("T.I.D.E.", "Tide", None), ("Harbor (Piano Version)", "Harbor [Piano Version]", None), ("Harbor - Low Tide", "Harbor / Low Tide", None),
    ("Harbor. Lights", "Harbor, Lights", None), ("Harbor Lights", "HARBOR LIGHTS", None), ("Гавань", "гавань", None), ("Don't Wait", "Dont Wait", None),
    # The file's is evidently the worse.
    ("harbor lights", "Harbor Lights", "auto"), ("HARBOR LIGHTS", "Harbor Lights", "auto"), ("Harbor_Lights", "Harbor Lights", "auto"),
    ("Harbor\\Tide", "Harbor/Tide", "auto"), ("Caf? Noir", "Café Noir", "auto"), ("dont wait", "Don't Wait", "auto")])
def test_a_small_difference_from_one_page_changes_a_title_only_where_the_files_is_evidently_the_worse(tag, page, mode):
    told = _told(_compared([_file(1, tag), *FILES[1:]], PAIRS, titles=(page, *TITLES[1:])))
    assert told == ([("title", page, mode, "web")] if mode else [])


def test_what_the_library_owner_approved_or_kept_is_not_weighed_again():
    files, change = [_file(1, "T.I.D.E."), *FILES[1:]], ("title", 1, 1, "T.I.D.E.", "Tide")
    row = _row(files, PAIRS, titles=("Tide", *TITLES[1:]))
    assert [found["proposed_value"] for found in compare_stored_album(row, None, {change})["rows"]] == ["Tide"]


def test_a_pages_capitals_never_replace_the_tags_where_no_language_says_how_a_title_is_written():
    page = ("song 1", "HARBOR lights", "Paper Lanterns")

    assert _told(_compared([_file(1, "Song 1"), _file(2, "Harbor Lights"), _file(3, "Paper lanterns")], PAIRS[:3], titles=page)) == []


def _listed(*titles, length=200):
    """A stored Discogs release's tracks, each ``length`` seconds long."""
    return [{"disc": 1, "position": str(n), "title": title, "length": length * 1000} for n, title in enumerate(titles, 1)]


OTHER = ("Another Song", *TITLES[1:])
UNCERTAIN = {"state": "release", "certainty_tier": "cautious", "release_mbid": "r", "release_title": "Another Album", "web_beside_release": True}
FOUND = {"discogs_release_id": 7, "discogs_title": "Another Album", "discogs_artists": [{"name": "Amberline"}], "web_beside_release": True}


@pytest.mark.parametrize("release", [
    UNCERTAIN, {**FOUND, "discogs_tracks": _listed(*OTHER)}, {**FOUND, "discogs_tracks": _listed(*TITLES, length=260)},
    {**FOUND, "discogs_tracks": _listed(*TITLES, "One More")}, {**UNCERTAIN, "richer_discogs_tracks": _listed(*OTHER)}])
def test_a_certain_page_wins_over_an_uncertain_release(release):
    compared = _compared(FILES, PAIRS, title="amber cedar", **release)

    assert _told(compared) == [("album", "Amber Cedar", "auto", "web")] and compared["web_page_url"] == PAGE


@pytest.mark.parametrize("release, title, source", [
    ({**FOUND, "discogs_tracks": _listed(*TITLES)}, "Another Album", "discogs"),
    # Two releases, the MusicBrainz one uncertain: the page never goes before the certain Discogs one.
    ({**UNCERTAIN, "richer_discogs_tracks": _listed(*TITLES)}, "Another Album", "musicbrainz")])
def test_a_certain_discogs_release_goes_before_a_page(release, title, source):
    compared = _compared(FILES, PAIRS, title="amber cedar", **release)

    assert [row[1:4:2] for row in _told(compared) if row[0] == "album"] == [(title, source)] and compared["web_page_url"] is None


def test_a_page_the_library_owner_chose_wins_over_a_certain_release_too():
    compared = _compared(FILES, PAIRS, title="amber cedar", **{**FOUND, "discogs_tracks": _listed(*TITLES), "web_beside_release": False})

    assert _told(compared) == [("album", "Amber Cedar", "auto", "web")]


def test_the_stored_source_is_the_one_the_tags_were_compared_with():
    from datetime import datetime, timezone

    from music_app.services import musicbrainz_corrections_postgres as store

    for titles, expected in ((TITLES, ("discogs", None, 7)), (OTHER, ("web", PAGE, None))):
        stored = []

        class Connection:
            def execute(self, sql, params=None):
                key = {"album_id": 1, "library_id": 1, "album_key": "amber"}
                rows = {store._ALBUM_KEYS_SQL: [key], store._SIGNATURES_SQL: [{
                    **key, "release_mbid": None, "discogs_release_id": 7, "web_page_url": PAGE, "signature": "new", "stored_signature": "old"}],
                    store._COMPARE_SQL: [{**key, **_row(FILES, PAIRS, **FOUND, discogs_tracks=_listed(*titles))}]}.get(sql, [])
                if sql is store._STORE_SQL:
                    stored.extend(__import__("json").loads(params["albums"]))
                return type("Result", (), {"fetchall": lambda _self: rows})()

        store.MusicBrainzCorrectionsPostgresRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://none"})._refresh_albums(
            Connection(), [1], datetime(2026, 12, 24, tzinfo=timezone.utc))
        assert [(album["source"], album["web_page_url"], album["discogs_release_id"]) for album in stored] == [expected]


def test_what_the_page_leaves_out_changes_nothing():
    compared = _compared(FILES, PAIRS, web_title=None, web_artist=None, title="Something Else", artist_name="Someone")

    assert compared["rows"] == []


def test_a_titles_spelling_is_applied_on_a_certain_page_whose_lengths_do_not_all_agree():
    files = [{**FILES[0], "duration_seconds": 900}, *FILES[1:]]

    assert _told(_compared(files, PAIRS, title="amber cedar")) == [("album", "Amber Cedar", "auto", "web")]
    assert _told(_compared(files, PAIRS, title="amber cedar", waits=True)) == [("album", "Amber Cedar", "review", "web")]


def test_a_doubtful_answer_changes_nothing_by_itself():
    compared = _compared([_file(1, "dawn over slate"), *FILES[1:]], PAIRS, waits=True)

    assert _told(compared) == [("title", "Dawn Over Slate", "review", "web")] and compared["review_whole"]


@pytest.mark.parametrize("changes, mode", [({}, "review"), ({"web_chosen": True}, "auto")])
def test_a_page_that_lists_more_than_the_files_gives_the_album_no_title_by_itself(changes, mode):
    alone = [_file(1, "Winter Atlas")]
    compared = _compared(alone, [_pair(1, 6)], title="Winter Atlas", web_title="Harbour Songs: Remixes", **changes)
    assert ("album", "Harbour Songs: Remixes", mode, "web") in _told(compared)
    # With a file for every track the title is the page's.
    assert _told(_compared(FILES, PAIRS, title="Winter Atlas", web_title="Harbour Songs: Remixes")) == [("album", "Harbour Songs: Remixes", "auto", "web")]


@pytest.mark.parametrize("tag, page, told", [
    ("Гавань", "Гавань (GAVAN)", False), ("Гавань", "ГАВАНЬ [Gavan]", False), ("Gavan", "Гавань (Gavan)", False), ("Гавань (Gavan)", "Гавань", False),
    ("Гавань", "Маяк (Mayak)", True), ("Гавань", "Гавань (feat. Mara Voss)", True), ("Gavan", "Гавань", True)])
def test_a_name_with_its_form_in_another_script_beside_it_is_no_other_name(tag, page, told):
    compared = _compared(FILES, PAIRS, artist_name=tag, web_artist=page, web_artists_own=True)
    assert [row["mode"] for row in compared["rows"] if row["field"] == "album_artist"] == (["review"] if told else [])


@pytest.mark.parametrize("proof, told", [
    ({}, False), ({"web_other_artists": ["Amberline"]}, False), ({"web_other_artists": ["Mara Voss"]}, True), ({"web_artists_own": True}, True), ({"web_chosen": True}, True)])
def test_another_artist_needs_more_than_one_page_and_waits_even_then(proof, told):
    pairs = [{**pair, "artist": "Mara Voss"} for pair in PAIRS]
    compared = _told(_compared([_file(1, "dawn over slate"), *FILES[1:]], pairs, web_artist="Mara Voss", **proof))

    assert ("title", "Dawn Over Slate", "auto", "web") in compared
    assert (("album_artist", "Mara Voss", "review", "web") in compared) is told and any(row[0] == "artist" for row in compared) is told


@pytest.mark.parametrize("tag, page, mode", [
    ("Amberline & Mara Voss", "Amberline, Mara Voss", None), ("Amberline / Mara Voss", "Amberline, Mara Voss", None), ("Янтарь и Гавань", "Янтарь & Гавань", None),
    ("Amberline & Mara Voss", "Amberline", None), ("Amberline", "Amberline & Mara Voss", "review"), ("Various Artists", "Amberline", "review"),
    ("Intérprete desconocido", "Amberline", "auto"), ("Amberline", "Various Artists", None)])
def test_the_same_artists_joined_otherwise_are_no_change_and_no_page_drops_one(tag, page, mode):
    files = [_file(n, title, artist=tag) for n, title in enumerate(TITLES, 1)]
    told = [row[2] for row in _told(_compared(files, PAIRS, artist_name=tag, web_artist=page)) if row[0] == "album_artist"]

    assert told == ([mode] if mode else [])


@pytest.mark.parametrize("url, ordered", [
    ("https://myspace.com/amberline/music/songs", False), ("https://pages.example/amberline/tracks", False), ("https://pages.example/playlist/7", False),
    ("https://tube.example/playlist?list=PL7", False), ("https://tube.example/playlist?list=OLAK5uy_7", True), ("https://pages.example/album/7/tracks", True),
    ("https://amberline.example/album/amber-cedar", True), (PAGE, True)])
def test_only_an_albums_own_list_says_an_order(url, ordered):
    files = [_file(1, "harbor lights"), _file(2, "dawn over slate"), *FILES[2:]]
    told = _told(_compared(files, [_pair(1, 2), _pair(2, 1), *PAIRS[2:]], web_page_url=url))

    assert [row[1] for row in told if row[0] == "title"] == ["Harbor Lights", "Dawn Over Slate"], "its titles count all the same"
    assert [row[1] for row in told if row[0] == "track_number"] == (["2", "1"] if ordered else [])


def test_an_edition_without_one_of_the_files_songs_gives_no_numbers():
    files = [*FILES[:4], _file(5, "Song of Another Edition"), _file(6, TITLES[5])]
    pairs, titles = [*PAIRS[:4], _pair(6, 5)], [*TITLES[:4], TITLES[5]]
    assert _compared(files, pairs, titles=titles)["rows"] == []
    longer = [*PAIRS[:4], _pair(5, 6), _pair(6, 7)]
    assert [row[1] for row in _told(_compared(files, pairs, titles=titles, longer_pairs=longer))] == ["6", "7"], "one that has them all does"
    copied = [*FILES[:5], _file(6, TITLES[5], at=7), _file(1, TITLES[0], track_id=11)]
    assert [row[1] for row in _told(_compared(copied, PAIRS))] == ["6"], "a copy the pairs leave out is no other song"


@pytest.mark.parametrize("word", ["Pista {}", "Titel {:02}", "Дорожка {}", "Piste n° {}", "Track {}", "トラック{}"])
def test_a_placeholder_in_any_language_is_replaced_whole_and_keeps_its_number(word):
    files = [_file(n, word.format(n), artist="Artista desconocido") for n in range(1, 7)]
    pairs = [_pair(1, 2), _pair(2, 1), *PAIRS[2:]]
    told = _told(_compared(files, pairs, title="Álbum desconocido (01/02/2003 4:05:06)", artist_name="Artista desconocido"))

    assert [row[:3] for row in told] == [("album", "Amber Cedar", "auto"), ("album_artist", "Amberline", "auto"),
                                         *(row for title in (TITLES[1], TITLES[0], *TITLES[2:]) for row in [("title", title, "auto")])]


def test_the_stored_pairs_say_which_file_is_which_track_and_no_file_is_renumbered_by_itself():
    files = [_file(1, "harbor lights"), _file(2, "dawn over slate"), *FILES[2:]]  # The two are exchanged.
    compared = _compared(files, [_pair(1, 2), _pair(2, 1), *PAIRS[2:]])

    assert sorted(_told(compared)) == [
        ("title", "Dawn Over Slate", "auto", "web"), ("title", "Harbor Lights", "auto", "web"),
        ("track_number", "1", "review", "web"), ("track_number", "2", "review", "web")]


def test_a_longer_edition_offers_its_numbers_and_nothing_else():
    titles = (*TITLES[:2], "Bonus Song", *TITLES[2:])
    pairs = [_pair(n, n if n < 3 else n + 1) for n in range(1, 7)]
    compared = _compared([_file(1, "dawn over slate"), *FILES[1:]], pairs, titles=titles, waits=True, decided_by="app", web_title="Amber Cedar Deluxe")

    assert _told(compared) == [("track_number", str(n + 1), "review", "web") for n in range(3, 7)]


def test_a_longer_editions_numbers_come_beside_the_corrections_of_the_page_that_has_the_files():
    longer = [_pair(n, n if n < 3 else n + 1) for n in range(1, 7)]
    compared = _compared([_file(1, "dawn over slate"), *FILES[1:]], PAIRS, longer_pairs=longer)

    assert _told(compared) == [("title", "Dawn Over Slate", "auto", "web"), *(("track_number", str(n + 1), "review", "web") for n in range(3, 7))]


def test_numbers_of_a_longer_edition_do_not_mix_with_the_discs_of_the_page():
    longer = [_pair(n, n + 1) for n in range(1, 7)]
    two_discs = [_pair(n, n if n < 4 else n - 3, disc=1 if n < 4 else 2) for n in range(1, 7)]
    listed = [{"disc": 1 if n < 3 else 2, "title": title, "length": 200_000} for n, title in enumerate(TITLES)]

    numbers = [row["proposed_value"] for row in _compared(FILES, two_discs, web_tracks=listed, longer_pairs=longer)["rows"] if row["field"] == "track_number"]
    assert numbers == ["1", "2", "3"], "those of the page's own second disc"


def test_an_album_with_only_its_year_put_right_is_not_listed_as_waiting():
    year = {"field": "year", "disc_number": 0, "track_number": 0, "current_value": "2001", "proposed_value": "1999", "kind": "original_year"}
    compared = _compared(FILES, PAIRS, waits=True, state="release_group", proposals=[year])

    assert [row["mode"] for row in compared["rows"]] == ["auto"] and not compared["review_whole"]


def test_no_file_moves_to_another_disc_by_itself():
    pairs = [_pair(n, n if n < 4 else n - 3, disc=1 if n < 4 else 2) for n in range(1, 7)]
    files = [{**file, "disc_number": None} for file in FILES]
    compared = _compared(files, pairs, web_tracks=[{"disc": 1 if n < 3 else 2, "title": title, "length": 200_000} for n, title in enumerate(TITLES)])
    moved = [row for row in compared["rows"] if row["field"] in ("disc_number", "disc_total", "track_number")]

    assert {row["proposed_value"] for row in moved if row["field"] == "disc_number"} >= {"2"} and {row["mode"] for row in moved} == {"review"}


@pytest.mark.parametrize("page", [{}, {"decided_by": "app", "waits": True}])
def test_what_musicbrainz_itself_says_of_the_album_stands_beside_a_page(page):
    year = {"field": "year", "disc_number": 0, "track_number": 0, "current_value": "2001", "proposed_value": "1999", "kind": "original_year"}
    compared = _compared(FILES, PAIRS, state="release_group", proposals=[year], rename_from="Amberline", rename_to="Amber Line", **page)
    alone = compare_stored_album({**_row(FILES, PAIRS, state="release_group", proposals=[year], rename_from="Amberline", rename_to="Amber Line"),
                                  "web_page_url": None})

    def own(told):
        return sorted((row["kind"], row["field"], row["proposed_value"], row["mode"]) for row in told["rows"] if row["kind"] in ("original_year", "artist_rename"))
    # The release group's year is known: it is applied with a page and without one.
    assert ("original_year", "year", "1999", "auto") in own(alone) and len(own(alone)) > 1
    assert own(compared) == own(alone)


def test_a_file_without_a_pair_is_left_alone():
    files = [*FILES, _file(7, "bonus of another edition")]

    assert _compared(files, PAIRS)["rows"] == []


def test_every_copy_of_a_song_gets_the_change():
    files = [_file(1, "dawn over slate"), *FILES[1:], _file(1, "dawn over slate", track_id=11)]
    compared = _compared(files, [*PAIRS, _pair(11, 1)])

    assert {row["proposed_value"] for row in compared["rows"]} == {"Dawn Over Slate"}
    # One place in the album is one change, and it reaches both files there.
    assert [(row["disc_number"], row["track_number"], row.get("local_track_id")) for row in compared["rows"]] == [(1, 1, None)]


def test_files_without_numbers_get_the_pages_and_each_is_told_apart():
    files = [_file(n, title, at=0) for n, title in enumerate(TITLES, 1)]
    compared = _compared(files, PAIRS)

    numbers = [row for row in compared["rows"] if row["field"] == "track_number"]
    assert [(row["proposed_value"], row["local_track_id"], row["mode"]) for row in numbers] == [(str(n), n, "review") for n in range(1, 7)]


@pytest.mark.parametrize("pairs, files, mode", [
    (PAIRS, FILES, "auto"), (PAIRS[:3], FILES[:3], "auto"),  # Tracks the album lacks are no doubt about those it has.
    (PAIRS, [*FILES, _file(7, "Extra")], "review"), (PAIRS, [{**FILES[0], "duration_seconds": 260}, *FILES[1:]], "review"),
    (PAIRS, [_file(1, "Another Song"), *FILES[1:]], "review")])
def test_a_tracks_artist_is_changed_by_itself_only_where_every_file_is_its_track_of_the_page(pairs, files, mode):
    pairs = [{**pair, "artist": "Amberline Trio"} for pair in pairs]
    assert ("artist", "Amberline Trio", mode, "web") in _told(_compared(files, pairs, web_artists_own=True))
    assert ("artist", "Amberline Trio", "review", "web") in _told(_compared(files, pairs)), "a page of somebody else's only suggests it"
    assert ("album_artist", "Amberline Trio", "review", "web") in _told(_compared(files, pairs, web_artist="Amberline Trio", web_artists_own=True))


def test_the_owners_page_is_the_source_over_a_release_found_automatically():
    """The page is read for such an album only where the library owner chose it; the release beside it then says nothing."""
    files = [_file(1, "Dawn over Slat"), *FILES[1:]]
    release = {"discogs_release_id": 77, "discogs_title": "Other", "discogs_artists": [], "discogs_tracks": [
        {"disc": 1, "title": f"Other {n}", "length": 200_000, "position": str(n), "artists": [], "section": None} for n in range(1, 7)]}
    compared = _compared(files, PAIRS, decided_by="owner", **release)

    assert {(field, value, source) for field, value, _mode, source in _told(compared)} == {("title", "Dawn Over Slate", "web")}
    waiting = _compared(files, PAIRS, decided_by="owner", waits=True, **release)
    assert {mode for _field, _value, mode, _source in _told(waiting)} == {"review"}


def _reordered(*pages, files=FILES, release=("Harbor Lights", "Paper Lanterns", "The Long field", "Dawn Over Slate", "Quiet Engine", "Winter Atlas"), **changes):
    """A certain match to a release with the songs in another order, as the matcher stores it, beside ``pages`` that prove the album."""
    known = [title.casefold() for title in release]
    places = {track["track_number"]: known.index(track["title"].casefold()) + 1 for track in files}
    row = {"state": "release", "certainty_tier": None, "release_mbid": "r", "release_title": "Amber Cedar", "title": "Amber Cedar", "artist_name": "Amberline",
           "artist_credit": [{"name": "Amberline", "artist_name": "Amberline", "join_phrase": ""}],
           "media": [{"position": 1, "tracks": [{"position": n, "title": title, "length": 200_000} for n, title in enumerate(release, 1)]}],
           "match_quality": "reordered", "track_order_differs": True, "tracks": files, "pages_beside_order": list(pages),
           "track_pairing": [{"disc_number": 1, "track_number": own, "release_disc": 1, "release_position": place, "local_track_id": own, "joined": False}
                             for own, place in places.items()],
           "proposals": [{"field": "track_number", "disc_number": 1, "track_number": own, "current_value": str(own), "proposed_value": str(place), "kind": "track_order"}
                         for own, place in places.items() if own != place], **changes}
    return {(row["field"], row["track_number"]): (row["proposed_value"], row["mode"]) for row in compare_stored_album(row)["rows"]}


def _proven(*titles, url=PAGE, length=200):
    return {"url": url, "title": "Amber Cedar", "tracks": [{"disc": 1, "title": title, "length": length * 1000} for title in titles]}


RENUMBERED = {("track_number", 1): ("4", "auto"), ("track_number", 2): ("1", "auto"), ("track_number", 3): ("2", "auto"), ("track_number", 4): ("3", "auto")}
SPELT = {("title", 4): ("The Long field", "auto")}


def test_a_proven_page_in_the_files_order_keeps_their_numbers_and_titles_beside_a_release_in_another_order():
    assert _reordered() == {**RENUMBERED, **SPELT}
    assert _reordered(_proven(*TITLES)) == {place: (number, "review") for place, (number, _mode) in RENUMBERED.items()}
    assert _reordered(_proven(*TITLES), release_title="Amber cedar").keys() == RENUMBERED.keys()  # The album's own title too.
    # Another proven page with the release's order takes nothing from it.
    assert not any(mode == "auto" for _value, mode in _reordered(_proven("Harbor Lights", *TITLES[2:4], TITLES[0], *TITLES[4:]), _proven(*TITLES)).values())


@pytest.mark.parametrize("page", [
    _proven("Harbor Lights", "Paper Lanterns", "The Long Field", "Dawn Over Slate", "Quiet Engine", "Winter Atlas"),  # It confirms the release's order.
    _proven(*TITLES[:5]), _proven(*TITLES, "One More"), _proven(*TITLES, length=260), _proven(*TITLES, url="https://pages.example/artist/songs")])
def test_a_release_in_another_order_renumbers_where_no_proven_page_has_the_files_in_theirs(page):
    assert _reordered(page) == {**RENUMBERED, **SPELT}


def test_a_title_the_page_and_the_release_both_write_otherwise_follows_what_they_agree_on():
    files = [*FILES[:3], _file(4, "the long field"), *FILES[4:]]
    release = ("Harbor Lights", "Paper Lanterns", "The Long Field", "Dawn Over Slate", "Quiet Engine", "Winter Atlas")
    assert _reordered(_proven(*TITLES), files=files, release=release)["title", 4] == ("The Long Field", "auto")
    assert _reordered(_proven(*TITLES[:3], "The Long-Field", *TITLES[4:]), files=files, release=release)["title", 4] == ("The Long Field", "review")


def test_files_without_numbers_have_no_order_of_their_own_to_keep():
    files = [{**FILES[0], "track_number": 1}, *FILES[1:5], {**FILES[5], "track_number": 0}]
    assert _reordered(_proven(*TITLES), files=files)["track_number", 1] == ("4", "auto")
