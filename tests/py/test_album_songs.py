"""The songs of an album whose files hold several each (``album_songs``), and how a page is compared with them: invented albums."""
from music_app.services.album_asked_names import compared
from music_app.services.album_research_check import check_given_page
from music_app.services.album_songs import album_songs, cuts_of

RELEASE = "22222222-2222-4222-8222-222222222222"
SHOP = "https://shop.example/amber-cedar"
LISTED = [("Harbour", 200), ("Low Tide", 240), ("Paper Lanterns", 187), ("The Long Field", 301), ("Quiet Engine", 154)]
MEDIA = [{"position": 1, "tracks": [{"position": place, "title": title, "length": seconds * 1000}
                                    for place, (title, seconds) in enumerate(LISTED, 1)]}]
PAGE = "Amberline - Amber Cedar (1993)\n" + "\n".join(
    f"{number}. {title}   {seconds // 60}:{seconds % 60:02d}" for number, (title, seconds) in enumerate(LISTED, 1)) + "\nReviews\nA quiet record."


def _file(number, seconds, title="Amber Cedar"):
    return {"id": number, "title": title, "corrected_title": None, "corrected_track_number": None, "duration_seconds": seconds,
            "disc_number": 1, "track_number": number}


def _album(files, **values):
    return {"artist": "Amberline", "title": "Amber Cedar", "file_count": len(files), "tracks": files, **values}


ONE = [_file(1, 1083)]
SIGNED = {"signals": ["whole_release_in_one_file"], "release_mbid": RELEASE, "media": MEDIA}


def test_one_file_matched_to_a_whole_release_holds_that_releases_songs_each_with_its_start():
    songs, source = album_songs(_album(ONE, **SIGNED))
    assert source == {"release_mbid": RELEASE}
    assert [(song["title"], song["track_number"], song["start"], song["id"], song["in_file"]) for song in songs] == [
        ("Harbour", 1, 0, 1, True), ("Low Tide", 2, 200_000, 1, True), ("Paper Lanterns", 3, 440_000, 1, True),
        ("The Long Field", 4, 627_000, 1, True), ("Quiet Engine", 5, 928_000, 1, True)]
    assert cuts_of(songs)[1] == {"disc": 1, "number": 1, "start": 200_000}


def test_a_few_long_files_take_the_releases_songs_in_order():
    sides = [_file(1, 440, "Side A"), _file(2, 642, "Side B")]
    songs, _source = album_songs(_album(sides, **{**SIGNED, "signals": ["release_in_several_files"]}))
    assert [(song["id"], song["start"]) for song in songs] == [(1, 0), (1, 200_000), (2, 0), (2, 187_000), (2, 488_000)]


def test_without_the_matchers_signal_the_page_that_cut_the_files_tells_the_songs():
    listed = [{"disc": 1, "title": title, "length": seconds * 1000} for title, seconds in LISTED]
    cuts = [{"disc": 1, "number": 1, "start": start} for start in (0, 200_000, 440_000, 627_000, 928_000)]
    songs, source = album_songs(_album(ONE, cut_page={"url": SHOP, "tracks": listed, "cuts": cuts}))
    assert source == {"url": SHOP} and [song["start"] for song in songs] == [0, 200_000, 440_000, 627_000, 928_000]


def test_files_that_are_the_songs_or_that_nothing_tells_of_have_none():
    files = [_file(place, seconds, title) for place, (title, seconds) in enumerate(LISTED, 1)]
    assert album_songs(_album(files, **SIGNED)) is None, "as many files as the release has tracks"
    assert album_songs(_album(ONE)) is None, "nothing stored says what the file holds"
    assert album_songs(_album(ONE, signals=["whole_release_in_one_file"], release_mbid=None)) is None
    assert album_songs(_album([_file(1, 700)], **SIGNED)) is None, "the file is not as long as the release's songs together"
    assert album_songs(_album([])) is None


def test_a_page_is_compared_with_the_songs_and_kept_as_one_that_cuts_the_file():
    album = _album(ONE, **SIGNED)
    page = check_given_page(SHOP, PAGE, album)
    assert page["proves_album"] and page["problem"] is None
    assert page["paired"] == {}, "no song is a file"
    assert [cut["start"] for cut in page["cuts"]] == [0, 200_000, 440_000, 627_000, 928_000]
    assert page["match_note"].endswith("5 tracks in 1 file.")
    # A page of other songs is told so by their names, not by the count of files.
    other = PAGE.replace("Low Tide", "Salt Road").replace("Paper Lanterns", "Night Ferry").replace("The Long Field", "Glass Pier")
    assert not check_given_page(SHOP, other, album)["proves_album"]


def test_the_release_that_told_the_songs_is_judged_by_the_files_themselves():
    album = _album(ONE, **SIGNED)
    assert compared(album, release_mbid=RELEASE) is album
    told = compared(album, url=SHOP)
    assert told["songs_in_files"] == 1 and len(told["tracks"]) == 5
    assert compared(told, url=SHOP) is told, "compared once"
