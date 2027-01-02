"""Which of an album's values a proof compares (``album_asked_names.compared``): invented albums."""
from music_app.services.album_asked_names import asked_names, compared
from music_app.services.album_research_check import ONE_FILE, check_discogs_release, check_given_page

REST = [("Paper Lanterns", 187), ("The Long Field", 301), ("Quiet Engine", 154)]
RELEASE = "22222222-2222-4222-8222-222222222222"
SHOP = "https://shop.example/amber-cedar"
SECONDS_APART = 60


def _album(**values):
    return {"artist": "Amberline", "title": "Amber Ceder", "corrected_title": "Amber Cedar", "corrected_artist": None, "file_count": 2,
            "corrected_from": {"url": None, "release_mbid": RELEASE, "discogs_release_id": None},
            "tracks": [{"id": 1, "title": "Harbor", "corrected_title": "Harbour", "duration_seconds": 200, "disc_number": 1,
                        "track_number": 2, "corrected_track_number": 1},
                       {"id": 2, "title": "Low Tide", "corrected_title": None, "duration_seconds": 240, "disc_number": 1,
                        "track_number": 1, "corrected_track_number": 2},
                       *({"id": 3 + place, "title": title, "corrected_title": None, "duration_seconds": seconds, "disc_number": 1,
                          "track_number": 3 + place, "corrected_track_number": None} for place, (title, seconds) in enumerate(REST))], **values}


def _told(album):
    return album["title"], [(track["title"], track["track_number"], track.get("file_track_number")) for track in album["tracks"]]


def test_a_page_and_another_release_are_compared_with_the_corrected_values_written_into_the_files_or_not():
    corrected = ("Amber Cedar", [("Harbour", 1, 2), ("Low Tide", 2, 1), ("Paper Lanterns", 3, 3), ("The Long Field", 4, 4), ("Quiet Engine", 5, 5)])
    assert _told(compared(_album(), url=SHOP)) == corrected
    assert _told(compared(_album(), discogs_release_id=4411)) == corrected
    assert _told(compared(_album(), release_mbid="33333333-3333-4333-8333-333333333333")) == corrected
    assert asked_names(_album()) == [("Amberline", "Amber Cedar"), ("Amberline", "Amber Ceder")]


def test_the_source_the_corrections_came_from_is_judged_by_the_files_own_values():
    album = _album()
    assert compared(album, release_mbid=RELEASE.upper()) is album
    # The same release as a page of the web is that source too.
    assert compared(album, url=f"https://musicbrainz.org/release/{RELEASE}") is album
    web = _album(corrected_from={"url": "https://www.shop.example/amber-cedar/", "release_mbid": None, "discogs_release_id": None})
    assert compared(web, url=SHOP) is web and _told(compared(web, release_mbid=RELEASE))[0] == "Amber Cedar"
    discogs = _album(corrected_from={"url": None, "release_mbid": None, "discogs_release_id": 4411})
    assert compared(discogs, discogs_release_id="4411") is discogs
    assert compared(discogs, url="https://www.discogs.com/release/4411-Amber-Cedar") is discogs
    assert _told(compared(discogs, url="https://www.discogs.com/release/44"))[0] == "Amber Cedar"


def test_an_album_without_corrections_is_compared_as_it_is():
    plain = {"artist": "Amberline", "title": "Amber Cedar", "tracks": [{"id": 1, "title": "Harbour", "track_number": 1}]}
    assert compared(plain, url=SHOP) is plain


LISTED = [("Harbour", 200), ("Low Tide", 240), *REST]
PAGE = "Amberline - Amber Cedar (1993)\n" + "\n".join(
    f"{number}. {title}   {seconds // 60}:{seconds % 60:02d}" for number, (title, seconds) in enumerate(LISTED, 1)) + "\nReviews\nA quiet record."


def test_a_page_that_writes_the_corrected_titles_proves_the_album_and_keeps_each_files_own_number():
    page = check_given_page(SHOP, PAGE, _album())
    assert page["proves_album"] and page["problem"] is None
    # Listed track 1 is the file numbered 2 in its tags.
    assert page["places"] == {0: (1, 2), 1: (1, 1), 2: (1, 3), 3: (1, 4), 4: (1, 5)}


def test_the_page_the_corrections_came_from_does_not_prove_itself():
    album = _album(corrected_from={"url": SHOP, "release_mbid": None, "discogs_release_id": None})
    assert not check_given_page(SHOP, PAGE, album)["proves_album"]


def test_a_discogs_release_is_compared_with_titles_corrected_from_musicbrainz_and_not_with_its_own():
    release = {"release_id": 4411, "title": "Amber Cedar", "artists": [{"name": "Amberline"}], "released": "2011",
               "tracks": [{"title": title, "length": seconds * 1000} for title, seconds in LISTED]}
    assert check_discogs_release(_album(), release)["proves_album"]
    own = _album(corrected_from={"url": None, "release_mbid": None, "discogs_release_id": 4411})
    assert not check_discogs_release(own, release)["proves_album"]


def test_an_album_in_one_file_is_cut_by_the_pages_list_and_says_so_where_the_lengths_are_too_far_apart_to_cut():
    album = {"artist": "Amberline", "title": "Amber Cedar", "file_count": 1,
             "tracks": [{"id": 1, "title": "Amber Cedar", "duration_seconds": 1084, "disc_number": 1, "track_number": 1}]}
    page = check_given_page(SHOP, PAGE, album)
    assert (page["proves_album"], page["match_note"], [cut["start"] for cut in page["cuts"]]) == (
        True, "5 tracks in 1 file.", [0, 200_000, 440_000, 627_000, 928_000])
    # About as long as the whole list, and not near enough to say where each song starts.
    longer = {**album, "tracks": [{**album["tracks"][0], "duration_seconds": 1084 + SECONDS_APART}]}
    page = check_given_page(SHOP, PAGE, longer)
    assert (page["proves_album"], page["problem"]) == (False, ONE_FILE)
    # A single song beside an album's list is not that.
    song = {**album, "tracks": [{**album["tracks"][0], "duration_seconds": 200}]}
    assert check_given_page(SHOP, PAGE, song)["problem"] != ONE_FILE
