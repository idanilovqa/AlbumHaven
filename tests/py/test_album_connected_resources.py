"""An album's connected resources as the panel lists them (``album_connected_resources.resources_of``): invented rows."""
from music_app.services.album_connected_resources import BY_APP, BY_CLAUDE, BY_YOU, NOT_READ, PASTED, resources_of

RELEASE, GROUP = "22222222-2222-4222-8222-222222222222", "33333333-3333-4333-8333-333333333333"
SHOP = "https://shop.example/amber"


def _page(url=SHOP, **values):
    return {"url": url, "site": "shop.example", "title": "Amber Cedar", "added_by": None, "origin": None, "decided_by": None,
            "match_note": None, "has_tracks": True, "paired": True, "proves": True, **values}


def _row(**values):
    return {"state": None, "decision_source": None, "release_mbid": None, "release_group_mbid": None, "musicbrainz_title": None,
            "discogs_release_id": None, "discogs_title": None, "tag_source": None, "tag_release_mbid": None,
            "tag_discogs_release_id": None, "tag_page_url": None, "own_source": None, "own_reference": None, "pages": [], **values}


def _told(row):
    return [(item["source"], item["how"], item["removable"], item["tag_source"], item["tag_source_by"]) for item in resources_of(row)]


def test_an_album_with_nothing_connected_has_no_resource():
    assert resources_of(_row()) == []


def test_musicbrainz_and_discogs_come_before_the_pages_and_only_a_page_its_owner_added_can_be_taken_off():
    row = _row(state="release", release_mbid=RELEASE, musicbrainz_title="Amber Cedar", discogs_release_id=4411, discogs_title="Amber Cedar",
               tag_source="musicbrainz", tag_release_mbid=RELEASE,
               pages=[_page(added_by="chosen"), _page("https://shop.example/pasted", added_by="pasted"), _page("https://shop.example/found"),
                      _page("https://shop.example/own", origin="own_look"),
                      _page("https://www.metal-archives.com/albums/Amberline/Amber_Cedar/7", origin="unread_link", paired=False, proves=False)])

    assert _told(row) == [("musicbrainz", BY_APP, False, True, "app"), ("discogs", BY_APP, False, False, None),
                          ("web", BY_YOU, True, False, None), ("web", PASTED, True, False, None), ("web", BY_CLAUDE, False, False, None),
                          ("web", BY_APP, False, False, None), ("web", NOT_READ, True, False, None)]
    listed = resources_of(row)
    assert [item["reference"] for item in listed[:3]] == [RELEASE, "4411", SHOP]
    assert listed[0]["url"] == f"https://musicbrainz.org/release/{RELEASE}" and listed[1]["url"] == "https://www.discogs.com/release/4411"
    assert [item["has_tracks"] for item in listed] == [True, True, True, True, True, True, False]


def test_the_mark_is_on_the_source_the_stored_comparison_used_and_says_whose_choice_it_is():
    row = _row(state="release", release_mbid=RELEASE, decision_source="manual", discogs_release_id=4411, pages=[_page(added_by="chosen")],
               tag_source="web", tag_page_url=SHOP, own_source="web", own_reference=SHOP)
    assert _told(row) == [("musicbrainz", BY_YOU, False, False, None), ("discogs", BY_APP, False, False, None), ("web", BY_YOU, True, True, "you")]
    # A choice the comparison does not follow (its page no longer fits the files) marks nothing.
    assert [item[3] for item in _told({**row, "tag_source": "discogs", "tag_discogs_release_id": 4411, "tag_page_url": None})] == [False, True, False]
    assert _told({**row, "tag_source": "discogs", "tag_discogs_release_id": 4411, "tag_page_url": None})[1][4] == "app"


def test_a_release_group_alone_is_a_resource_without_a_track_list_named_by_its_own_id():
    group, = resources_of(_row(state="release_group", release_group_mbid=GROUP, tag_source="musicbrainz"))
    assert (group["reference"], group["has_tracks"], group["tag_source"]) == (GROUP, False, False)
    assert group["url"] == f"https://musicbrainz.org/release-group/{GROUP}"


def test_a_discogs_release_that_is_also_one_of_the_pages_is_listed_once():
    listed = resources_of(_row(discogs_release_id=4411, pages=[_page("https://www.discogs.com/release/4411", added_by="chosen")]))
    assert [(item["source"], item["how"]) for item in listed] == [("web", BY_YOU)]
