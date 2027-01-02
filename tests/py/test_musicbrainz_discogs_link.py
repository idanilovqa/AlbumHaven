"""A release Discogs found for an album, looked up on MusicBrainz (0446): MusicBrainz releases are hard to find
by search alone, so the Discogs release's URL relation, else its artist, title, track count and lengths, name a
MusicBrainz release. That release is one more candidate the matcher's own rules decide; the answer is kept per
Discogs release."""
from __future__ import annotations

from music_app.services.musicbrainz_client import MusicBrainzClient
from music_app.services.musicbrainz_enrichment import _Mirror
from music_app.services.musicbrainz_release_identity import _discogs_linked_unresolved, musicbrainz_release_for_discogs

SONGS = [("Cinder Road", 241), ("Paper Lantern", 198), ("Glass Orchard", 305), ("Low Tide Choir", 222)]
LINKED, SEARCHED, GROUP = ("00000000-0000-4000-8000-00000000a001", "00000000-0000-4000-8000-00000000a002",
                           "00000000-0000-4000-8000-00000000a0f1")
DISCOGS_ID = 4401


def _discogs_release(songs=SONGS, link=None):
    return {"id": DISCOGS_ID, "title": "Ember Valley", "artists": ["Quill Harbor"], "link": link,
            "tracks": [{"disc": 1, "title": title, "length": seconds * 1000} for title, seconds in songs]}


def _album(songs=SONGS, **discogs):
    return {"id": 31, "title": "Ember Valley", "year": 2011, "discogs_release": _discogs_release(**discogs),
            "tracks": [{"title": title, "track_number": n, "disc_number": 1, "duration_seconds": seconds}
                       for n, (title, seconds) in enumerate(songs, 1)]}


class Client:
    get_json = None

    def __init__(self, *, linked=(LINKED,), searched=(), remote=SONGS, count=None):
        self.asked, self.linked, self.searched, self.remote, self.count = [], list(linked), list(searched), remote, count

    def lookup_discogs_release_link(self, discogs_release_id):
        self.asked.append(("link", discogs_release_id))
        return {"classification": "complete" if self.linked else "not_found", "release_mbids": self.linked}

    def search_releases(self, title, **kwargs):
        self.asked.append(("search", title, kwargs.get("credit_name")))
        return {"classification": "complete" if self.searched else "not_found", "releases": [
            {"id": mbid, "title": "Ember Valley", "date": "2011", "release_group_id": GROUP,
             "release_group_title": "Ember Valley", "track_count": self.count or len(self.remote), "credits": []}
            for mbid in self.searched]}

    def lookup_release_tracklist(self, release_id):
        self.asked.append(("tracklist", release_id))
        return {"classification": "complete", "release": {
            "id": release_id, "title": "Ember Valley", "date": "2011", "release_group_id": GROUP,
            "artist_credit": [{"name": "Quill Harbor", "artist_name": "Quill Harbor", "join_phrase": "",
                               "artist_mbid": "00000000-0000-4000-8000-00000000a0e1"}],
            "media": [{"position": 1, "track_count": len(self.remote), "tracks": [
                {"position": n, "title": title, "length": seconds * 1000}
                for n, (title, seconds) in enumerate(self.remote, 1)]}]}}


def test_the_discogs_release_url_names_the_musicbrainz_release():
    client = Client()
    found = musicbrainz_release_for_discogs(_discogs_release(), _Mirror(client, 10), {})
    assert found == {"state": "found", "release_mbid": LINKED, "how": "url_relation"}
    assert client.asked == [("link", DISCOGS_ID)]


def test_without_a_url_relation_the_artist_and_title_search_finds_the_release_whose_tracks_agree():
    client = Client(linked=(), searched=(SEARCHED,))
    found = musicbrainz_release_for_discogs(_discogs_release(), _Mirror(client, 10), {})
    assert found == {"state": "found", "release_mbid": SEARCHED, "how": "tracks"}
    assert client.asked[:2] == [("link", DISCOGS_ID), ("search", "Ember Valley", "Quill Harbor")]


def test_a_searched_release_with_another_track_count_or_other_lengths_is_not_the_discogs_release():
    other_count = Client(linked=(), searched=(SEARCHED,), count=7)
    assert musicbrainz_release_for_discogs(_discogs_release(), _Mirror(other_count, 10), {}) \
        == {"state": "not_found", "release_mbid": None, "how": None}
    assert ("tracklist", SEARCHED) not in other_count.asked
    longer = Client(linked=(), searched=(SEARCHED,), remote=[(title, seconds + 40) for title, seconds in SONGS])
    assert musicbrainz_release_for_discogs(_discogs_release(), _Mirror(longer, 10), {})["state"] == "not_found"


def test_a_spent_budget_answers_nothing_so_nothing_is_kept():
    assert musicbrainz_release_for_discogs(_discogs_release(), _Mirror(Client(), 0), {}) is None


def _unresolved(album_id=31, state="unresolved", diagnostic="no_title_match"):
    return {"local_album_id": album_id, "state": state, "diagnostic": diagnostic, "signals": []}


def test_the_linked_release_is_a_candidate_the_matchers_rules_decide():
    albums, results, releases, links = [_album()], [_unresolved()], {}, {}
    _discogs_linked_unresolved(albums, results, releases, links, _Mirror(Client(), 20), credited=lambda release: True)
    assert (results[0]["state"], results[0]["release_mbid"]) == ("release", LINKED)
    assert "discogs_link" in results[0]["signals"] and "artist_differs" not in results[0]["signals"]
    assert LINKED in releases
    assert links == {DISCOGS_ID: {"state": "found", "release_mbid": LINKED, "how": "url_relation"}}


def test_a_linked_release_whose_tracks_do_not_fit_the_files_decides_nothing_but_the_link_is_kept():
    albums, results, links = [_album()], [_unresolved()], {}
    client = Client(remote=[("Other Song", 100), ("Another", 120)])
    _discogs_linked_unresolved(albums, results, {}, links, _Mirror(client, 20), credited=lambda release: True)
    assert results[0] == _unresolved()
    assert links[DISCOGS_ID]["state"] == "found"


def test_a_release_credited_to_another_artist_is_decided_and_flagged():
    albums, results = [_album()], [_unresolved(state="release_group", diagnostic=None)]
    _discogs_linked_unresolved(albums, results, {}, {}, _Mirror(Client(), 20), credited=lambda release: False)
    assert results[0]["state"] == "release" and "artist_differs" in results[0]["signals"]


def test_a_kept_answer_is_used_without_asking_and_decided_or_copy_albums_are_never_asked():
    client = Client()
    kept = {"state": "found", "release_mbid": LINKED, "how": "url_relation"}
    albums = [_album(link=kept), {**_album(), "id": 32}, {**_album(), "id": 33}, {**_album(), "id": 34},
              {**_album(), "id": 35, "discogs_release": None}]
    results = [_unresolved(), {"local_album_id": 32, "state": "release", "release_mbid": SEARCHED, "signals": []},
               _unresolved(33, diagnostic="duplicate"), _unresolved(34, diagnostic="budget_exhausted"),
               _unresolved(35)]
    links = {}
    _discogs_linked_unresolved(albums, results, {}, links, _Mirror(client, 20), credited=lambda release: True)
    assert results[0]["release_mbid"] == LINKED and links == {}
    assert client.asked == [("tracklist", LINKED)]
    assert [result["state"] for result in results[1:]] == ["release", "unresolved", "unresolved", "unresolved"]


def test_a_kept_not_found_answer_asks_nothing():
    client = Client()
    album = _album(link={"state": "not_found", "release_mbid": None, "how": None})
    results = [_unresolved()]
    _discogs_linked_unresolved([album], results, {}, {}, _Mirror(client, 20), credited=lambda release: True)
    assert results == [_unresolved()] and client.asked == []


def test_the_client_reads_the_releases_a_discogs_release_url_relates_to():
    asked = []

    def get_json(url, user_agent):
        asked.append(url)
        return {"relations": [
            {"type": "discogs", "target-type": "release", "ended": False, "release": {"id": LINKED}},
            {"type": "discogs", "target-type": "release", "ended": True, "release": {"id": SEARCHED}},
            {"type": "discogs", "target-type": "release", "ended": False, "release": {"id": "not-an-mbid"}}]}, {}

    client = MusicBrainzClient(base_url="http://mirror.test/ws/2", user_agent="Album Haven tests", get_json=get_json)
    assert client.lookup_discogs_release_link(DISCOGS_ID) == {"classification": "complete", "release_mbids": [LINKED]}
    assert asked == ["http://mirror.test/ws/2/url?resource=https%3A%2F%2Fwww.discogs.com%2Frelease%2F4401"
                     "&inc=release-rels&fmt=json"]
    missing = MusicBrainzClient(base_url="http://mirror.test/ws/2", user_agent="Album Haven tests",
                                get_json=lambda url, user_agent: (None, {"http_status": 404}))
    assert missing.lookup_discogs_release_link(DISCOGS_ID) == {"classification": "not_found", "release_mbids": []}
    assert client.lookup_discogs_release_link(0)["classification"] == "invalid_request"


def test_a_discogs_find_queues_the_artists_albums_for_the_matcher_and_an_empty_answer_does_not():
    from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentChain

    queued = []

    class Step:
        def __init__(self, result):
            self.result = result

        def process_next(self, *, worker_id, **_options):
            return self.result

        def queue_artist(self, local_artist_id):
            pass

    class Albums(Step):
        def queue_discogs_found(self, local_artist_id):
            queued.append(local_artist_id)

    idle = {"processed": False, "state": "idle"}
    for fallback, lookup, expected in (
            ({"processed": False}, {"processed": True, "found": 2, "local_artist_id": 11}, [11]),
            ({"processed": True, "classification": "found", "local_artist_id": 12}, idle, [12]),
            ({"processed": False}, {"processed": True, "found": 0, "local_artist_id": 13}, []),
            ({"processed": True, "classification": "not_found", "local_artist_id": 14}, idle, [])):
        queued.clear()
        MusicBrainzEnrichmentChain(Step(idle), Albums(idle), Step(fallback), album_discogs_processor=Step(lookup)) \
            .process_next(worker_id="w")
        assert queued == expected


def test_the_matcher_queues_a_discogs_find_without_forcing_the_artists_decided_albums():
    from music_app.services.musicbrainz_release_identity import MusicBrainzAlbumReleaseProcessor

    class Repository:
        enqueued = []

        def enqueue(self, **kwargs):
            self.enqueued.append(kwargs)
            return 1

    repository = Repository()
    MusicBrainzAlbumReleaseProcessor(repository=repository, client=None, now=lambda: "now").queue_discogs_found(11)
    assert repository.enqueued == [{"reason": "discogs_release_found", "observed_at": "now", "local_artist_id": 11}]


def test_two_albums_with_one_discogs_release_ask_for_it_once():
    client = Client()
    albums, results, links = [_album(), {**_album(), "id": 32}], [_unresolved(), _unresolved(32)], {}
    _discogs_linked_unresolved(albums, results, {}, links, _Mirror(client, 20), credited=lambda release: True)
    assert [result["release_mbid"] for result in results] == [LINKED, LINKED]
    assert client.asked.count(("link", DISCOGS_ID)) == 1
