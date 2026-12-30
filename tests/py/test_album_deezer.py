"""The Deezer step, with invented replies: what counts as the album, what is kept, and what no answer leaves behind."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from music_app.services.album_deezer import DeezerLook, ask_deezer
from tests.py.test_album_research_check import ALBUM, SECONDS, TITLES

LINK = "https://www.deezer.com/album/7001"


class Api:
    """A search that finds album 7001 by Amberline, and its track list."""

    def __init__(self, *, title="Amber Cedar", artist="Amberline", tracks=None, found=None, fails=None):
        self.tracks = tracks if tracks is not None else list(zip(TITLES, SECONDS))
        self.found = found if found is not None else [{"id": 7001, "title": title, "artist": {"name": artist}, "nb_tracks": len(self.tracks)}]
        self.fails, self.asked = fails or {}, []

    def __call__(self, path, params):
        self.asked.append((path, dict(params)))
        kind = "search" if path.startswith("search") else "tracks"
        if kind in self.fails:
            return self.fails[kind]
        if kind == "search":
            return 200, {"data": self.found, "total": len(self.found)}
        return 200, {"data": [{"title": title, "duration": length, "disk_number": 1, "track_position": n}
                              for n, (title, length) in enumerate(self.tracks, 1)]}


def _look(api, album=ALBUM):
    return DeezerLook(api).look(album)


def test_an_album_deezer_lists_by_this_artist_and_title_with_the_files_tracks_is_the_album_and_only_its_link_is_kept():
    api = Api()
    page = _look(api).proven

    assert (page["url"], page["site"], page["proves_album"], page["match_kind"], page["file_count"]) == (LINK, "deezer.com", True, "exact", 5)
    assert page["match_note"] == "Deezer lists this album: 5 tracks with the same titles and lengths."
    assert (page["tracks"], page["title"], page["artist"], page["year"], page["label"], page["places"]) == ([], None, None, None, None, {})
    assert api.asked == [("search/album", {"q": 'artist:"Amberline" album:"Amber Cedar"', "limit": "10"}), ("album/7001/tracks", {"limit": "200"})]


@pytest.mark.parametrize("changes, counts", [
    ({}, True), ({"artist": "AMBERLINE"}, True),
    ({"artist": "Somebody Else"}, False), ({"title": "Another Record"}, False),
    ({"tracks": list(zip(TITLES[:4], SECONDS))}, False),
    ({"tracks": [*zip(TITLES, SECONDS), ("More", 60)]}, False),
    ({"tracks": [(title, length + 60) for title, length in zip(TITLES, SECONDS)]}, False),
    ({"tracks": [("Another" if n == 2 else title, length) for n, (title, length) in enumerate(zip(TITLES, SECONDS))]}, False),
    ({"found": []}, False), ({"found": [{"id": 7001, "title": "Amber Cedar", "artist": "Amberline"}]}, False), ({"found": [{"id": "x", "title": "Amber Cedar", "artist": {"name": "Amberline"}}]}, False)])
def test_only_this_artists_album_of_this_title_with_every_files_track_counts(changes, counts):
    look = _look(Api(**changes))
    assert (look.proven is not None) is counts and look.again is None and not look.found


def test_the_corrected_names_are_asked_first_then_the_files_own_and_few_lists_are_read():
    album = {**ALBUM, "artist": "Amberlin", "corrected_artist": "Amberline"}
    api = Api(found=[{"id": 7000 + n, "title": "Amber Cedar", "artist": {"name": "Amberline"}} for n in range(6)], tracks=[("Other", 100)])
    assert _look(api, album).proven is None
    searches = [params["q"] for path, params in api.asked if path == "search/album"]
    assert searches == ['artist:"Amberline" album:"Amber Cedar"', 'artist:"Amberlin" album:"Amber Cedar"']
    assert [path for path, _params in api.asked if path != "search/album"] == [f"album/{7000 + n}/tracks" for n in range(3)], "three lists, each once"


def test_a_quote_in_a_name_cannot_change_the_search():
    api = Api(found=[])
    _look(api, {**ALBUM, "title": 'Amber "Cedar" album:"x'})
    assert api.asked[0][1]["q"] == 'artist:"Amberline" album:"Amber Cedar album: x"'


def test_a_page_the_owner_refused_and_an_album_without_lengths_are_left_alone():
    refused = Api()
    assert _look(refused, {**ALBUM, "rejected": [LINK]}).proven is None and [path for path, _params in refused.asked] == ["search/album"]
    for album in ({**ALBUM, "tracks": []}, {**ALBUM, "tracks": [{**track, "duration_seconds": None} for track in ALBUM["tracks"]]}, {**ALBUM, "artist": ""}):
        api = Api()
        look = _look(api, album)
        assert look.proven is None and look.again is None and not api.asked, "nothing is asked about it"


@pytest.mark.parametrize("kind", ["search", "tracks"])
@pytest.mark.parametrize("reply, again", [
    ((0, None), 3600.0), ((503, None), 3600.0), ((200, None), 3600.0), ((429, None), 60.0),
    ((200, {"error": {"type": "Exception", "message": "Quota limit exceeded", "code": 4}}), 60.0),
    ((200, {"error": {"type": "Exception", "message": "Service busy", "code": 700}}), 60.0),
    ((200, {"error": {"type": "DataException", "message": "no data", "code": 800}}), None), ((404, None), None), ((400, None), None), ((403, None), None), ((451, None), None)])
def test_no_answer_is_no_answer_about_the_album_and_a_refusal_is_one(kind, reply, again):
    look = _look(Api(fails={kind: reply}))
    assert look.proven is None and look.again == again


def test_a_request_goes_to_the_api_alone_without_a_key_and_names_only_the_program():
    sent = []

    class Connection:
        def __init__(self, host, timeout):
            sent.append((host, timeout))

        def request(self, method, path, headers):
            sent.append((method, path, headers))

        def getresponse(self):
            return SimpleNamespace(status=200, read=lambda _limit: b'{"data": []}')

        def close(self):
            sent.append("closed")

    assert ask_deezer(connect=Connection)("search/album", {"q": 'artist:"A b" album:"C"', "limit": "10"}) == (200, {"data": []})
    assert sent == [("api.deezer.com", 20), ("GET", "/search/album?q=artist%3A%22A+b%22+album%3A%22C%22&limit=10",
                                             {"User-Agent": "AlbumHaven", "Accept": "application/json"}), "closed"]

    class Silent(Connection):
        def getresponse(self):
            raise OSError("no route")

    assert ask_deezer(connect=Silent)("album/1/tracks", {}) == (0, None)
