"""A release suggested for an unmatched album beside the album's own files (``album_suggested_matches``): invented albums."""
import pytest

from music_app.services.album_suggested_matches import RENAME, REORDER, compare, matches_of, titles_proven_by

GROUP, RELEASE, OTHER = (f"{digit * 8}-{digit * 4}-4{digit * 3}-8{digit * 3}-{digit * 12}" for digit in "123")
SONGS = (("Cedar Lantern", 200), ("Harbour Bell", 245), ("Winter Mile", 187), ("Paper Heron", 312))
CREDIT = [{"name": "Harbourline", "artist_mbid": OTHER, "artist_name": "Harbourline", "join_phrase": ""}]


def _files(songs=SONGS):
    return [{"id": number, "title": title, "duration_seconds": seconds, "disc_number": 1, "track_number": number}
            for number, (title, seconds) in enumerate(songs, 1)]


def _media(songs=SONGS):
    return [{"position": 1, "tracks": [{"position": number, "title": title, "length": seconds and seconds * 1000}
                                       for number, (title, seconds) in enumerate(songs, 1)]}]


def _suggested(*media, **values):
    editions = [{"mbid": mbid, "title": "Harbour Lights", "release_date": "1998-04-01", "artist_credit": CREDIT, "media": listed}
                for mbid, listed in zip((RELEASE, OTHER), media)]
    return {"release_group_mbid": GROUP, "title": "Harbour Lights", "year": "1998", "artist_credit": None, "tracks_agree": 0,
            "track_count": 4, "editions": editions, **values}


def _changes(comparison):
    return [row["change"] for row in comparison["rows"]]


def _matches(row, files=None, artist="Harbourline", year=1998):
    return matches_of([row], _files() if files is None else files, artist=artist, year=year)


RENAMED = (SONGS[0], ("Bell of the Harbour Night", 245), *SONGS[2:])


def test_the_same_lengths_in_place_under_another_title_propose_that_title_alone():
    found = compare(_files(), _media(RENAMED))
    assert (found["finding"], found["paired"], found["lengths"]) == (RENAME, 4, 4)
    assert _changes(found) == [None, {"field": "title", "old": "Harbour Bell", "new": "Bell of the Harbour Night"}, None, None]


def test_songs_in_another_order_propose_their_places_and_never_a_title():
    found = compare(_files((SONGS[0], SONGS[2], SONGS[1], SONGS[3])), _media())
    assert (found["finding"], found["paired"]) == (REORDER, 4)
    assert _changes(found) == [None, {"field": "position", "old": "2", "new": "3"}, {"field": "position", "old": "3", "new": "2"}, None]


def test_an_order_without_lengths_is_no_finding():
    unknown = [(title, 0) for title, _seconds in SONGS]
    assert compare(_files((SONGS[0], SONGS[2], SONGS[1], SONGS[3])), _media(unknown))["finding"] is None


def test_the_same_list_proposes_nothing_and_a_song_only_the_release_has_comes_last():
    assert (compare(_files(), _media())["finding"], _changes(compare(_files(), _media()))) == (None, [None] * 4)

    found = compare(_files(SONGS[:3]), _media())
    assert (found["finding"], found["paired"], len(found["rows"])) == (None, 3, 4)
    last = found["rows"][-1]
    assert (last["key"], last["title"], last["remote_title"], last["remote_seconds"]) == ("release-1-4", None, "Paper Heron", 312)


def test_a_suggestion_names_its_fitting_edition_and_what_speaks_for_it():
    match, = _matches(_suggested(_media(SONGS[:2]), _media()))
    assert (match["release_mbid"], match["reference"], match["track_count"]) == (OTHER, f"https://musicbrainz.org/release/{OTHER}", 4)
    assert (match["evidence"], match["artist"], match["year"]) == (["All 4 lengths", "Artist", "Year"], "Harbourline", "1998")


@pytest.mark.parametrize("values, artist, shown", [
    ({"tracks_agree": 0, "track_count": 9}, "Harbourline", None),
    ({"tracks_agree": 1, "track_count": 9}, "Harbourline", None),
    ({"tracks_agree": 6, "track_count": 9}, "Harbourline", ["6 of 9 tracks", "Artist", "Year"]),
    ({"tracks_agree": 6, "track_count": 9}, "Someone Else", ["6 of 9 tracks", "Year"]),
    ({"tracks_agree": 1, "track_count": 9}, "Someone Else", None)])
def test_a_group_without_a_fitting_edition_is_named_by_itself_and_one_without_the_songs_is_not_shown_whoever_made_it(values, artist, shown):
    matches = _matches(_suggested(artist_credit=CREDIT, **values), artist=artist)
    assert [match["evidence"] for match in matches] == ([shown] if shown else [])
    for match in matches:
        assert (match["reference"], match["release_mbid"], match["comparison"]) == (f"https://musicbrainz.org/release-group/{GROUP}", None, None)


def test_an_edition_with_the_albums_title_artist_and_year_and_other_songs_is_no_suggestion():
    others = [("Slate Roof", 100), ("Long Weather", 131), ("Tin Whistle", 402), ("Old Ferry", 77)]
    assert _matches(_suggested(_media(others))) == []


def test_the_albums_titles_with_other_lengths_are_no_suggestion_and_a_translated_list_with_its_lengths_is():
    assert _matches(_suggested(_media([(title, seconds + 60) for title, seconds in SONGS]))) == []
    translated = [(title, seconds) for title, (_own, seconds) in zip(("Kedr", "Kolokol", "Zima", "Tsaplya"), SONGS)]
    match, = _matches(_suggested(_media(translated)))
    assert (match["release_mbid"], match["comparison"]["finding"]) == (RELEASE, RENAME)


def test_each_edition_that_has_as_many_of_the_songs_is_offered_with_what_tells_it_apart():
    row = _suggested([{**_media()[0], "format": "CD"}], [{**_media((*SONGS, ("Night Ferry", 222)))[0], "format": "Vinyl"}])
    row["editions"][0].update(country="SE", disambiguation=None)
    row["editions"][1].update(country="JP", disambiguation="bonus track")
    row["editions"].append({**row["editions"][0], "mbid": GROUP, "media": _media(SONGS[:3])})

    matches = _matches(row)

    assert [(match["release_mbid"], match["edition"], match["track_count"]) for match in matches] == [
        (RELEASE, ["Sweden", "CD"], 4), (OTHER, ["Japan", "Vinyl", "bonus track"], 5)], "the one with fewer of the songs is not"


def _discogs(songs, lengths=("3:20", "4:05", "3:07", "5:12")):
    return {"discogs_release_id": 77, "discogs_tracks": [{"title": title, "length": length} for (title, _), length in zip(songs, lengths)], "pages": []}


def _page(songs, site="shop.example"):
    return {"discogs_release_id": None, "discogs_tracks": None, "pages": [
        {"url": f"https://{site}/lights", "site": site, "tracks": [{"title": title, "length": seconds * 1000} for title, seconds in songs]}]}


@pytest.mark.parametrize("sources, url", [
    (_discogs(SONGS), "https://www.discogs.com/release/77"),
    (_discogs(SONGS, ("", "", "", "")), "https://www.discogs.com/release/77"),
    (_page(SONGS), "https://shop.example/lights"),
    (_discogs(RENAMED), None), (_discogs(SONGS[:3]), None), (_discogs(SONGS, ("3:20", "1:05", "3:07", "9:12")), None),
    (_page((SONGS[0], SONGS[2], SONGS[1], SONGS[3])), None),
    ({"discogs_release_id": None, "discogs_tracks": None, "pages": []}, None)])
def test_musicbrainz_is_wrong_about_titles_only_where_another_source_lists_the_albums_own(sources, url):
    proven = titles_proven_by(_files(), compare(_files(), _media(RENAMED)), sources)
    assert (proven and proven["url"]) == url


def test_the_source_that_proves_the_titles_has_its_sites_badge():
    proven = titles_proven_by(_files(), compare(_files(), _media(RENAMED)), _page(SONGS, "harbourline.bandcamp.com"))
    assert proven == {"site": "Bandcamp", "icon": "/static/images/icons/bandcamp-button-circle-aqua-64.png", "url": "https://harbourline.bandcamp.com/lights"}
