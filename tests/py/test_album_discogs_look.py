"""The free look at what Discogs lists under an album's artist: how the artist and the release are found, what is read,
and what counts. A made-up Discogs; no request leaves the test."""
from __future__ import annotations

from collections import Counter

import pytest

from music_app.services.album_discogs_look import DiscogsLook, DiscogsPause

TRACKS = (("Dawn Over Slate", 200), ("Copper Rain", 215), ("Low Tide", 187), ("North Gate", 240))
ALBUM = {"artist": "Mara Voss", "title": "Where Is Skjaeroy ?", "rejected": [], "tracks": [
    {"title": title, "duration_seconds": seconds, "disc_number": 1, "track_number": number}
    for number, (title, seconds) in enumerate(TRACKS, 1)]}
TITLE = "Where Is Skjærøy?"


def _release(tracks=TRACKS, *, title=TITLE, artist="Mara Voss"):
    return {"id": 0, "title": title, "artists": [{"name": artist}], "released": "2019", "labels": [],
            "tracks": [{"disc": 1, "title": name, "length": length and length * 1000} for name, length in tracks]}


UNTIMED = _release([(name, None) for name, _length in TRACKS])


class Discogs:
    """``listings``: what each artist's page lists; ``releases``: by id, a missing one as Discogs says it is."""

    def __init__(self, listings, releases, *, artists=((7, "Mara Voss"),), versions=(), down=(), results=()):
        self.listings, self.releases, self.artists, self.versions, self.down = listings, releases, artists, versions, down
        self.results = results
        self.asked = Counter()

    def _answer(self, name, **found):
        self.asked[name] += 1
        return {"classification": "provider_unavailable"} if name in self.down else {"classification": "complete", **found}

    def search_artists(self, _name):
        return self._answer("search", artists=[{"id": number, "name": name} for number, name in self.artists])

    def search_releases(self, *, limit, query=None, title=None):
        return self._answer("free text" if query else "title", releases=[{"id": number, "title": name} for number, name in self.results])

    def artist_releases(self, number, *, max_pages):
        return self._answer(f"artist {number}", releases=[
            {"kind": "release", "year": None, "main_release": None, **item} for item in self.listings.get(number, [])])

    def master_versions(self, number):
        return self._answer(f"versions {number}", versions=[{"id": version, "format": "CD"} for version in self.versions])

    def release(self, number):
        found = self._answer(f"release {number}")
        if found["classification"] != "complete":
            return found
        return {**found, "release": self.releases[number]} if number in self.releases else {"classification": "not_found"}


def test_an_album_spelt_otherwise_is_found_among_its_artists_releases_and_proven_by_its_lengths():
    discogs = Discogs({7: [{"id": 1, "title": "Low Water"}, {"id": 2, "title": TITLE}]}, {2: _release()})

    page, = DiscogsLook(discogs).look(ALBUM, [])

    assert (page["url"], page["match_kind"]) == ("https://www.discogs.com/release/2", "exact")
    assert discogs.asked == {"search": 1, "artist 7": 1, "release 2": 1}


def test_a_release_not_listed_under_the_artist_is_found_by_free_text():
    discogs = Discogs({7: []}, {3: _release()}, results=((2, "Mara Voss - Low Water"), (3, f"Mara Voss - {TITLE}")))

    assert [page["url"] for page in DiscogsLook(discogs).look(ALBUM, [])] == ["https://www.discogs.com/release/3"]
    assert discogs.asked == {"search": 1, "artist 7": 1, "free text": 1, "release 3": 1}


def test_an_artist_and_a_title_in_japanese_are_found_by_their_latin_names():
    pytest.importorskip("cutlet")
    discogs = Discogs({7: [{"id": 70, "title": "青い灯台"}]}, {70: _release(title="青い灯台", artist="東京鉄道")},
                      artists=((6, "大阪鉄道"), (7, "東京鉄道")))
    pages = DiscogsLook(discogs).look({**ALBUM, "artist": "Toukyou Tetsudou", "title": "Aoi Toudai"}, [])
    assert [page["url"] for page in pages] == ["https://www.discogs.com/release/70"]
    assert not discogs.asked["artist 6"]


def test_the_artist_musicbrainz_links_to_is_taken_without_a_search_and_listed_once_for_all_of_its_albums():
    discogs = Discogs({9: [{"id": 2, "title": TITLE}]}, {2: _release()})
    look = DiscogsLook(discogs)

    for title in (ALBUM["title"], "Unknown Album"):
        look.look({**ALBUM, "title": title}, ["https://example.org/9", "https://www.discogs.com/artist/9-Mara-Voss"])

    assert discogs.asked == {"artist 9": 1, "release 2": 1, "free text": 1, "title": 1}


def test_an_artist_of_another_name_and_a_sampler_are_left_alone():
    discogs = Discogs({7: [{"id": 2, "title": TITLE}]}, {2: _release()}, artists=((7, "Mara Vossberg"),))

    assert DiscogsLook(discogs).look(ALBUM, []) == () and discogs.asked == {"search": 1, "free text": 1, "title": 1}
    assert DiscogsLook(discogs).look({**ALBUM, "artist": "Various Artists"}, []) == () and discogs.asked["search"] == 1


def test_another_version_with_lengths_proves_what_the_main_release_only_names():
    discogs = Discogs({7: [{"id": 5, "kind": "master", "title": TITLE, "main_release": 2}]}, {2: UNTIMED, 3: _release()}, versions=(2, 3))

    page, = DiscogsLook(discogs).look(ALBUM, [])

    assert page["url"].endswith("/3") and page["proves_album"] and discogs.asked["release 2"] == 1


def test_a_release_without_lengths_confirms_the_album_by_its_names_and_says_so():
    page, = DiscogsLook(Discogs({7: [{"id": 2, "title": TITLE}]}, {2: UNTIMED})).look(ALBUM, [])

    assert (page["proves_album"], page["match_note"], page["lacks_lengths"]) == (True, "The page gives no lengths.", True)


@pytest.mark.parametrize("release", [
    _release([(name, None) for name, _length in TRACKS[:3]]), _release([(name, None) for name, _length in reversed(TRACKS)]),
    _release([(name, None) for name, _length in TRACKS], artist="Mara Vossberg"), _release([(name, length + 60) for name, length in TRACKS])])
def test_a_release_with_other_tracks_order_or_credit_is_not_kept(release):
    assert DiscogsLook(Discogs({7: [{"id": 2, "title": TITLE}]}, {2: release})).look(ALBUM, []) == ()


def test_a_refused_release_is_not_read_again():
    discogs = Discogs({7: [{"id": 2, "title": TITLE}]}, {2: _release()})

    assert DiscogsLook(discogs).look({**ALBUM, "rejected": ["https://www.discogs.com/release/2"]}, []) == ()
    assert not discogs.asked["release 2"]


def test_a_title_with_many_releases_costs_a_bounded_number_of_requests():
    discogs = Discogs({7: [{"id": number, "title": TITLE} for number in range(1, 200)]}, {})

    assert DiscogsLook(discogs).look(ALBUM, []) == ()
    assert sum(count for name, count in discogs.asked.items() if name.startswith("release")) == 8


@pytest.mark.parametrize("down", [("search",), ("artist 7",), ("release 2",), ("free text",), ("title",)])
def test_while_discogs_does_not_answer_the_album_waits(down):
    look = DiscogsLook(Discogs({7: [{"id": 2, "title": TITLE}]}, {2: _release([("Other", 9)])}, down=down))

    with pytest.raises(DiscogsPause):
        look.look(ALBUM, [])


def test_an_outage_that_lasts_never_makes_a_release_count_as_missing():
    discogs = Discogs({7: [{"id": 2, "title": TITLE}]}, {2: _release()})
    look = DiscogsLook(discogs)
    look._listing("Mara Voss", [])
    discogs.down = ("search", "release 2", "free text", "title")
    for _time in range(5):
        with pytest.raises(DiscogsPause):
            look.look(ALBUM, [])


@pytest.mark.parametrize("first, down", [({"id": 2, "title": TITLE}, "release 2"),
                                         ({"id": 5, "kind": "master", "title": TITLE, "main_release": 2}, "versions 5")])
def test_what_discogs_never_shows_does_not_hold_the_album_up_for_good(first, down):
    other = {"id": 6, "kind": "master", "title": TITLE, "main_release": None}
    look = DiscogsLook(Discogs({7: [first, other]}, {3: _release()}, versions=(3,), down=(down,)))
    for _time in range(2):
        with pytest.raises(DiscogsPause):
            look.look(ALBUM, [])

    assert look.look(ALBUM, [])[0]["url"].endswith("/3")


def test_corrected_names_are_asked_with_first_and_the_files_own_still_find_and_prove():
    corrected = {**ALBUM, "title": TITLE, "corrected_title": "Quite Another Name", "corrected_artist": "Mara Voss Trio"}
    asked = []

    class Named(Discogs):
        def search_artists(self, name):
            asked.append(name)
            return super().search_artists(name)

        def search_releases(self, *, limit, query=None, title=None):
            asked.append(query or title)
            return super().search_releases(limit=limit, query=query, title=title)
    discogs = Named({7: []}, {3: _release()}, results=((3, f"Mara Voss - {TITLE}"),))

    assert [page["url"] for page in DiscogsLook(discogs).look(corrected, [])] == ["https://www.discogs.com/release/3"]
    assert asked == ["Mara Voss Trio", "Mara Voss", "Mara Voss Trio Quite Another Name", "Quite Another Name", f"Mara Voss {TITLE}"]


def test_a_release_found_by_a_corrected_title_is_compared_with_it_unless_the_correction_came_from_that_release():
    corrected = {**ALBUM, "title": "Track Folder", "corrected_title": TITLE}
    discogs = Discogs({7: [{"id": 2, "title": TITLE}]}, {2: _release()})
    uncorrected, = DiscogsLook(Discogs({7: [{"id": 2, "title": "Track Folder"}]}, {2: _release()})).look({**ALBUM, "title": "Track Folder"}, [])

    page, = DiscogsLook(discogs).look(corrected, []) or [None]
    assert discogs.asked["release 2"] == 1, "it is found by the corrected title"
    assert not uncorrected["names_album"] and page == {**uncorrected, "names_album": True}, "a correction from elsewhere counts"
    own = {**corrected, "corrected_from": {"url": None, "release_mbid": None, "discogs_release_id": 2}}
    assert list(DiscogsLook(discogs).look(own, [])) == [uncorrected], "its own correction does not prove it"
