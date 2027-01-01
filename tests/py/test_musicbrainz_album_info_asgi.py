"""MusicBrainz Info routes: open, verify and save one album's MusicBrainz release."""
from __future__ import annotations

import pytest

from music_app.services.private_route_boundary import private_action_for_route
from tests.py.asgi_testing import collect_route_paths
from tests.py.test_musicbrainz_album_info import BAND, GROUP, RELEASE, Client, _group, _release, LOCAL
from tests.py.test_musicbrainz_enrichment_asgi import actor_with, app_for
from tests.py.test_musicbrainz_lookup_asgi import Service as LookupService
from tests.py.test_musicbrainz_lookup_asgi import request

PATH = "/api/musicbrainz/albums/identity"
EDIT = "library.album_identity.edit"
REVIEW = "library.metadata_matches.review"
CONTEXT = {"album": {"title": "Harbour Lights", "year": 1998, "tracks": LOCAL}, "current": None,
           "library_id": 3, "local_artist": "Harbourline"}


class Repository:
    def __init__(self, *, saved="saved", known=True, context=CONTEXT):
        self.saved, self.known, self.context, self.calls = saved, known, context, []

    def read(self, **values):
        self.calls.append(("read", values))
        return self.context and {"album": {"album_key": values["album_key"]}, "revision": "r1", "suggestions": []}

    def verify_context(self, **values):
        self.calls.append(("context", values))
        return self.context

    def given_discogs_release(self, **values):
        self.calls.append(("given", values))
        return {"id": 77, "title": "Harbour Lights"}

    def known_artist(self, mbid):
        self.calls.append(("known", mbid))
        return self.known

    def save(self, **values):
        self.calls.append(("save", values))
        if self.saved == "fail":
            raise RuntimeError("database unavailable")
        return self.saved


class ArtistClient(Client):
    def lookup_artist(self, mbid):
        self.calls.append(("artist", mbid))
        return {"classification": "matched", "artist": {"mbid": mbid, "canonical_name": "Harbourline"}}


def _app(repository, client=None, actor=None):
    app = app_for(actor or actor_with(REVIEW), LookupService())
    app.state.musicbrainz_album_info_repository, app.state.album_connected_resources = repository, Resources()
    app.state.album_suggested_matches = Suggested()
    app.state.musicbrainz_album_info_client = client or ArtistClient(
        groups={GROUP: _group()}, releases={RELEASE: _release()})
    return app


def test_the_three_routes_need_the_album_identity_action():
    paths = collect_route_paths(_app(Repository()))
    assert PATH in paths and f"{PATH}/verify" in paths
    for method, path in (("GET", PATH), ("POST", f"{PATH}/verify"), ("PUT", PATH)):
        assert private_action_for_route(method, path) == EDIT


def test_opening_reads_the_stored_album_and_asks_no_provider():
    repository, client = Repository(), ArtistClient()
    status, payload = request(_app(repository, client), "GET", f"{PATH}?album_key=ark")

    assert status == 200 and payload["revision"] == "r1"
    # With every source the album is connected to, for the same list the Problematic Files panel shows.
    assert [(row["site"], row["how"], row["tag_source"]) for row in payload["resources"]] == [("shop.example", "added by you", True)]
    assert payload["discogs_given"] is None
    assert [call[0] for call in repository.calls] == ["read", "context"], "without a Discogs page nobody looks for its release"
    assert client.calls == []


def test_opening_names_the_discogs_release_the_owner_connected():
    repository = Repository()
    app = _app(repository)
    page = {**Resources().list(library_id=3, album_key="ark")[0], "url": "https://www.discogs.com/release/77", "site": "Discogs"}
    app.state.album_connected_resources.list = lambda **_album: [page]
    status, payload = request(app, "GET", f"{PATH}?album_key=ark")
    assert (status, payload["discogs_given"]) == (200, {"id": 77, "title": "Harbour Lights"})
    assert repository.calls[-1] == ("given", {"library_id": 3, "album_key": "ark"})


def test_verify_answers_the_artist_line_and_tracklist_and_writes_nothing():
    repository = Repository()
    status, payload = request(_app(repository), "POST", f"{PATH}/verify",
                              json_body={"album_key": "ark", "reference": RELEASE})

    assert status == 200
    assert (payload["status"], payload["entity"], payload["release_mbid"]) == ("ok", "release", RELEASE)
    assert payload["artist_line"] == {"case": "will_belong", "previous": None}
    assert payload["tracklist"]["agrees"] is True
    assert [name for name, _values in repository.calls] == ["context"]


@pytest.mark.parametrize("reference,answer", [
    ("not an id", {"status": "invalid"}),
    (f"https://musicbrainz.org/artist/{BAND}", {"status": "wrong_entity", "entity": "artist"}),
])
def test_verify_says_what_is_wrong_with_a_reference(reference, answer):
    status, payload = request(_app(Repository()), "POST", f"{PATH}/verify",
                              json_body={"album_key": "ark", "reference": reference})
    assert (status, payload) == (200, answer)


def test_save_verifies_again_on_the_server_and_trusts_nothing_else():
    repository = Repository()
    status, payload = request(_app(repository), "PUT", PATH,
                              json_body={"album_key": "ark", "revision": "r1", "reference": RELEASE})

    assert (status, payload) == (200, {"status": "saved"})
    (name, save), = [call for call in repository.calls if call[0] == "save"]
    assert save["verified"]["decision"]["release_mbid"] == RELEASE
    assert (save["revision"], save["actor_account_id"], save["artist"]) == ("r1", 7, None)


def test_a_credited_artist_the_catalogue_lacks_is_looked_up_once_before_saving():
    repository, client = Repository(known=False), ArtistClient(groups={GROUP: _group()}, releases={RELEASE: _release()})
    request(_app(repository, client), "PUT", PATH, json_body={"album_key": "ark", "revision": "r1", "reference": RELEASE})

    assert client.calls.count(("artist", BAND)) == 1
    (save,) = [values for name, values in repository.calls if name == "save"]
    assert save["artist"]["mbid"] == BAND


def test_clear_saves_without_a_lookup():
    repository, client = Repository(), ArtistClient()
    status, _payload = request(_app(repository, client), "PUT", PATH,
                               json_body={"album_key": "ark", "revision": "r1", "clear": True})
    assert status == 200 and client.calls == []
    (save,) = [values for name, values in repository.calls if name == "save"]
    assert save["verified"] is None


@pytest.mark.parametrize("body", [
    {}, {"album_key": "ark", "reference": RELEASE}, {"album_key": "ark", "revision": "r1"},
    {"album_key": "", "revision": "r1", "reference": RELEASE},
    {"album_key": "ark", "revision": "r1", "reference": RELEASE, "credits": []},
    {"album_key": "ark", "revision": "r1", "clear": "yes"},
    {"album_key": "ark", "revision": "x" * 65, "reference": RELEASE},
])
def test_anything_but_one_album_one_revision_and_one_change_is_refused(body):
    repository = Repository()
    assert request(_app(repository), "PUT", PATH, json_body=body)[0] == 400
    assert not any(name == "save" for name, _values in repository.calls)


@pytest.mark.parametrize("saved,status", [("changed", 409), ("not_found", 404), ("fail", 503), ("unchanged", 200)])
def test_save_outcomes_are_readable(saved, status):
    assert request(_app(Repository(saved=saved)), "PUT", PATH,
                   json_body={"album_key": "ark", "revision": "r1", "reference": RELEASE})[0] == status


def test_a_reference_that_does_not_verify_saves_nothing():
    repository = Repository()
    assert request(_app(repository), "PUT", PATH,
                   json_body={"album_key": "ark", "revision": "r1", "reference": "nope"})[0] == 422
    down = Repository()
    assert request(_app(down, ArtistClient(down=True)), "PUT", PATH,
                   json_body={"album_key": "ark", "revision": "r1", "reference": RELEASE})[0] == 503
    assert not any(name == "save" for name, _values in [*repository.calls, *down.calls])


def test_an_unknown_album_is_not_found():
    assert request(_app(Repository(context=None)), "GET", f"{PATH}?album_key=ark")[0] == 404
    assert request(_app(Repository(context=None)), "POST", f"{PATH}/verify",
                   json_body={"album_key": "ark", "reference": RELEASE})[0] == 404


@pytest.mark.parametrize("actor", [
    actor_with(REVIEW, owner=False),
    actor_with("library.browse.read"),
], ids=["a member, not an administrator", "no capability"])
def test_without_permission_nothing_is_read_or_written(actor):
    repository = Repository()
    for method, path, body in (("GET", f"{PATH}?album_key=ark", None),
                               ("POST", f"{PATH}/verify", {"album_key": "ark", "reference": RELEASE}),
                               ("PUT", PATH, {"album_key": "ark", "revision": "r1", "reference": RELEASE})):
        assert request(_app(repository, actor=actor), method, path, json_body=body)[0] == 403
    assert repository.calls == []


SONGS = [("Dawn", 200), ("Harbour", 185), ("Lantern", 242), ("Winter", 330)]
URL = "https://shop.example/lights"


def _listed(songs):
    return "\n".join(["Harbour Lights", *(f"{n}. {title} {length // 60}:{length % 60:02}" for n, (title, length) in enumerate(songs, 1)), "Reviews", "Fine."])


class Pages:
    def __init__(self):
        self.chosen = []

    def one_copy(self, *, library_id, album_key):
        assert (library_id, album_key) == (3, "ark")
        return {"tracks": [{"id": n, "title": title, "duration_seconds": length, "disc_number": 1, "track_number": n}
                           for n, (title, length) in enumerate(SONGS, 1)], "copies": [], "file_count": 4}

    def choose(self, **values):
        self.chosen.append(values)


class PageRequests:
    def __init__(self, *, enabled=True, stored=None):
        self.on, self.stored, self.asked, self.kept = enabled, stored, [], []

    def enabled(self):
        return self.on

    def ask_claude(self, **values):
        self.asked.append(values)
        return self.on

    def keep(self, **values):
        self.kept.append(values)

    def read_page(self, *, library_id, album_key, url):
        return self.stored if self.stored and self.stored["url"] == url else None

    def link(self, *, library_id, album_key):
        return {"state": "asking", "url": URL, "message": None, "fit": None, "connected": None}


class Resources:
    def __init__(self):
        self.chosen = []

    def list(self, *, library_id, album_key):
        return [{"source": "web", "reference": URL, "url": URL, "site": "shop.example", "title": "Harbour Lights", "how": "added by you",
                 "removable": True, "tag_source": True, "tag_source_by": "app", "has_tracks": True}]

    def source(self, *, library_id, album_key, source, reference, album):
        assert (library_id, album_key, len(album["tracks"]), album["artist"]) == (3, "ark", 4, "Harbourline")
        if reference == "gone":
            return None
        answer = {"source": source, "reference": reference, "album_id": 41}
        if reference == LINK:
            return {**answer, "can": False, "reason": "This resource has no track list, so tags cannot be taken from it.", "fit": None}
        return {**answer, "can": True, "reason": None, "fit": {"files": 4, "same": 3, "by_title": 0, "apart": [], "apart_count": 0, "listed": 5}}

    def choose(self, **values):
        self.chosen.append(values)


class Suggested:
    """The releases suggested for the album, asked for with its artist and year."""
    def list(self, *, library_id, album_key, artist, year):
        assert (library_id, album_key, artist, year) == (3, "ark", "Harbourline", 1998)
        return [{"reference": f"https://musicbrainz.org/release/{RELEASE}", "release_mbid": RELEASE, "comparison": None}]


class Corrections:
    def __init__(self):
        self.calls = []

    def refresh(self, **values):
        self.calls.append(("refresh", values["album_ids"]))

    def album_rows(self, *, album_key):
        # As the store reads them: one album's rows do not repeat its key.
        row = {"field": "title", "disc_number": 1, "track_number": 2, "current_value": "Harbor", "proposed_value": "Harbour"}
        return [{**row, "state": "pending", "kind": "small_edit", "mode": "review"}, {**row, "track_number": 3, "state": "applied", "kind": "case"},
                {**row, "field": "album_artist", "track_number": 0, "state": "pending", "kind": "artist_rename"}]

    def decide(self, **values):
        self.calls.append(("decide", values["decision"], values["from_states"], values["rows"], values["actor_account_id"]))
        return len(values["rows"])


LINK = "https://www.metal-archives.com/albums/Harbourline/Harbour_Lights/7"


class Worker:
    woken = 0

    def wake(self):
        self.woken += 1


def _page_app(text, *, requests=None, worker=True, key="k"):
    app = _app(Repository())
    app.state.album_web_page_repository, app.state.album_page_requests = Pages(), requests or PageRequests()
    app.state.album_connected_resources, app.state.album_tag_source_corrections = Resources(), Corrections()
    app.state.album_web_page_reader = lambda _url: (text, None)
    app.state.album_web_page_host_address = lambda host: "93.184.216.34" if host == "shop.example" else None
    app.state.album_research_worker = Worker() if worker else None
    # The keys this machine may have are none of the test's.
    own = {name: value for name, value in dict(app.state.config or {}).items() if "_API_KEY_" not in name}
    app.state.config = {**own, "ALBUM_HAVEN_CLAUDE_API_KEY_1": key}
    return app


def _connect(app, **changes):
    return request(app, "PUT", f"{PATH}/web-page", json_body={"album_key": "ark", "url": URL, **changes})


def test_a_pasted_web_page_with_the_albums_songs_is_connected_at_once_and_can_be_taken_off():
    for method, path in (("PUT", f"{PATH}/web-page"), ("GET", f"{PATH}/web-page")):
        assert private_action_for_route(method, path) == EDIT
    app = _page_app(_listed(SONGS))
    pages, requests = app.state.album_web_page_repository, app.state.album_page_requests

    assert _connect(app) == (200, {"status": "saved"})
    chosen = pages.chosen[0]
    assert (chosen["library_id"], chosen["account_id"], chosen["page"]["url"], len(chosen["page"]["file_pairs"])) == (3, 7, URL, 4)
    assert request(app, "PUT", f"{PATH}/web-page", json_body={"album_key": "ark", "refuse": URL})[0] == 200
    assert (chosen["refused"], pages.chosen[1]["refused"], pages.chosen[1]["page"]) == (False, True, {"url": URL})
    assert _connect(app, url=None)[0] == _connect(app, confirmed="yes")[0] == _connect(app, proves_album=True)[0] == 400
    assert _connect(app, url="file:///c")[0] == _connect(app, url="http://127.0.0.1/a")[0] == _connect(app, url="http://localhost/a")[0] == 422
    assert len(pages.chosen) == 2 and not requests.asked and not requests.kept and not app.state.album_research_worker.woken


def test_fewer_than_half_of_the_songs_are_shown_and_connect_only_once_confirmed():
    app = _page_app(_listed([SONGS[0], ("Else", 91), ("Other", 92), ("Third", 93)]))
    pages, requests = app.state.album_web_page_repository, app.state.album_page_requests

    status, answer = _connect(app)
    assert status == 200 and (answer["status"], answer["fit"]["same"], answer["fit"]["files"]) == ("few_fit", 1, 4)
    assert not pages.chosen and requests.kept[0]["page"]["fit"] == answer["fit"] and not requests.asked

    requests.stored, app.state.album_web_page_reader = requests.kept[0]["page"], lambda _url: 1 / 0  # Known: not read again.
    # However the address is written.
    assert _connect(app, url=URL.replace("https:", "http:") + "#songs", confirmed=True) == (200, {"status": "saved"})
    assert pages.chosen[0]["page"]["pairs_wait"] and len(pages.chosen[0]["page"]["file_pairs"]) == 1


def test_a_page_without_a_list_is_left_to_claude_and_wakes_the_worker():
    app = _page_app("Harbour Lights")
    requests = app.state.album_page_requests

    assert _connect(app) == (200, {"status": "asking"})
    assert (requests.asked[0]["url"], requests.asked[0]["account_id"], app.state.album_research_worker.woken) == (URL, 7, 1)
    assert not requests.kept and not app.state.album_web_page_repository.chosen
    link = request(app, "GET", f"{PATH}/web-page?album_key=ark")[1]
    assert (link["state"], [match["release_mbid"] for match in link["matches"]]) == ("asking", [RELEASE])


def test_a_host_of_a_private_network_is_never_told_to_claude():
    app = _page_app("Harbour Lights")
    _status, answer = _connect(app, url="https://nas.family.example/lights")
    assert (answer["status"], app.state.album_page_requests.asked) == ("failed", []) and "public web" in answer["message"]


@pytest.mark.parametrize(("changes", "said"), [
    ({"requests": PageRequests(enabled=False)}, "Enhancement"), ({"worker": False}, "not set up"), ({"key": ""}, "not set up")])
def test_without_claude_the_reason_is_told_and_a_confirmed_page_is_still_kept_as_a_link(changes, said):
    app = _page_app("Harbour Lights", **changes)
    requests = app.state.album_page_requests

    status, answer = _connect(app)
    assert status == 200 and answer["status"] == "failed" and said in answer["message"]
    assert requests.kept[0]["message"] == answer["message"] and not requests.asked and not app.state.album_web_page_repository.chosen
    assert _connect(app, confirmed=True) == (200, {"status": "saved"})
    assert app.state.album_web_page_repository.chosen[0]["page"]["file_pairs"] is None and not requests.asked


DISCOGS = "https://www.discogs.com/release/77"


def _on_discogs(found):
    app = _page_app(None)
    app.state.album_discogs_client = type("Discogs", (), {"release": lambda _self, number: dict(found) if number == 77 else 1 / 0})()
    return app


def _discogs(songs):
    return {"classification": "complete", "release": {"title": "Harbour Lights", "artists": [], "released": None, "labels": [], "tracks": [
        {"disc": 1, "title": title, "length": length * 1000} for title, length in songs]}}


def test_a_discogs_release_is_read_through_discogs_and_stored_with_the_page():
    app = _on_discogs(_discogs(SONGS))
    assert _connect(app, url=f"{DISCOGS}-Lights") == (200, {"status": "saved"})
    chosen = app.state.album_web_page_repository.chosen[0]
    assert (chosen["page"]["url"], chosen["account_id"], chosen["discogs_release"]["release_id"]) == (DISCOGS, 7, 77)
    assert "discogs_release" not in chosen["page"] and not app.state.album_page_requests.asked


@pytest.mark.parametrize(("found", "url", "said"), [
    ({"classification": "not_found"}, DISCOGS, "no such release"), ({"classification": "provider_unavailable"}, DISCOGS, "did not answer"),
    (_discogs(SONGS), "https://www.discogs.com/master/5-Lights", "one release")])
def test_a_discogs_address_without_a_release_is_refused_also_when_confirmed(found, url, said):
    app = _on_discogs(found)
    # A page that was kept earlier under this address does not stand in for the release.
    app.state.album_page_requests.stored = {"url": url, "outcome": "fits"}
    for changes in ({}, {"confirmed": True}):
        status, answer = _connect(app, url=url, **changes)
        assert status == 422 and said in answer["detail"]
    assert not app.state.album_web_page_repository.chosen and not app.state.album_page_requests.asked


def test_a_discogs_release_with_other_songs_is_never_left_to_claude_and_stays_the_owners_choice():
    app = _on_discogs(_discogs([("Else", 91), ("Other", 92)]))
    status, answer = _connect(app, url=DISCOGS)
    assert status == 200 and answer["status"] == "failed"
    assert not app.state.album_page_requests.asked and not app.state.album_web_page_repository.chosen
    assert _connect(app, url=DISCOGS, confirmed=True) == (200, {"status": "saved"})
    assert app.state.album_web_page_repository.chosen[0]["discogs_release"]["release_id"] == 77


# --- Text pasted from a page, the album's resources and the source of its tags -------------------------------------


def _paste(app, text, **changes):
    return request(app, "POST", f"{PATH}/web-page/paste", json_body={"album_key": "ark", "url": URL, "text": text, **changes})


def test_the_paste_and_tag_source_routes_need_the_album_identity_action():
    paths = collect_route_paths(_app(Repository()))
    for method, path in (("POST", f"{PATH}/web-page/paste"), ("GET", f"{PATH}/web-page/tag-source"), ("PUT", f"{PATH}/web-page/tag-source")):
        assert path in paths and private_action_for_route(method, path) == EDIT


def test_a_pasted_track_list_that_fits_is_connected_at_once_as_pasted_and_downloads_nothing():
    app = _page_app("never read")
    app.state.album_web_page_reader = lambda _url: pytest.fail("A paste is not downloaded.")
    pages, requests = app.state.album_web_page_repository, app.state.album_page_requests

    assert _paste(app, _listed(SONGS) + "\nLabel: Lantern Records\nLine-up:\nJon Alder - drums") == (200, {"status": "saved", "message": None})
    page = pages.chosen[0]["page"]
    assert (page["added_by"], page["outcome"], len(page["file_pairs"]), page["label"]) == ("pasted", "fits", 4, "Lantern Records")
    assert [person["name"] for person in page["lineup"]] == ["Jon Alder"] and "text" not in page
    assert not requests.asked and not requests.kept and not app.state.album_research_worker.woken
    assert request(app, "GET", f"{PATH}/web-page?album_key=ark")[1]["resources"][0]["how"] == "added by you"


def test_a_paste_with_a_lineup_and_a_label_and_no_track_list_is_kept_and_is_no_error():
    app = _page_app("")
    status, answer = _paste(app, "Line-up:\nJon Alder - drums\nMary Winter - vocals\nLabel: Lantern Records\nRelease date: 1998")

    assert (status, answer) == (200, {"status": "saved", "message": "Line-up, label and release date saved. No track list found."})
    page = app.state.album_web_page_repository.chosen[0]["page"]
    assert (page["outcome"], page["file_pairs"], page["tracks"], page["year"]) == ("facts", None, [], 1998)
    assert not app.state.album_page_requests.asked


def test_text_the_app_cannot_make_a_list_of_goes_to_claude_once_and_is_held_only_in_memory():
    from music_app.services.album_given_page import PASTED_TEXTS

    app = _page_app("")
    text = "1. Dawn\n2. Harbour\nAlso by them:\n1. Else\n2. Other\n"
    assert _paste(app, text) == (200, {"status": "asking"})
    asked = app.state.album_page_requests.asked[0]
    assert (asked["url"], asked["pasted"], app.state.album_research_worker.woken) == (URL, True, 1)
    assert not app.state.album_web_page_repository.chosen and not app.state.album_page_requests.kept
    assert "Also by them" in PASTED_TEXTS.take({"library_id": 3, "album_key": "ark", "url": URL})


def test_without_claude_an_unreadable_paste_says_why_and_one_with_facts_still_keeps_them():
    app = _page_app("", requests=PageRequests(enabled=False))
    status, answer = _paste(app, "We played Harbour Lights there last summer and it was a fine evening for everybody who came along.")
    assert (status, answer["status"]) == (200, "failed")
    assert answer["message"] == "The app found no track list in this text. Only Claude can read this text, and AI is switched off: switch it on under Enhancement."
    assert not app.state.album_page_requests.asked and not app.state.album_web_page_repository.chosen

    unsure = "1. Dawn\n2. Harbour\nAlso by them:\n1. Else\n2. Other\nLabel: Lantern Records"
    assert _paste(app, unsure) == (200, {"status": "saved", "message": "Label saved. No track list found."})


def test_a_paste_that_does_not_even_name_the_album_is_never_paid_for():
    app = _page_app("")
    status, answer = _paste(app, "We were there last summer and it was a fine evening for everybody who came along.")

    assert (status, answer["status"], answer["message"]) == (200, "failed", "The app found no track list, line-up or label in this text.")
    assert not app.state.album_page_requests.asked and not app.state.album_research_worker.woken


def test_a_paste_of_another_album_shows_what_it_names_and_connects_nothing():
    app = _page_app("")
    status, answer = _paste(app, "1. Else 1:31\n2. Other 1:32\n3. Third 1:33\n4. Fourth 1:34\n")

    assert (status, answer["status"]) == (200, "failed") and answer["message"].startswith("None of this album's songs are in the pasted text.")
    assert not app.state.album_web_page_repository.chosen and not app.state.album_page_requests.asked


def test_a_paste_with_few_of_the_songs_is_shown_first_and_connects_when_confirmed():
    app = _page_app("")
    text = _listed([SONGS[0], ("Else", 91), ("Other", 92), ("Third", 93)])
    status, answer = _paste(app, text)
    assert status == 200 and (answer["status"], answer["fit"]["same"], answer["fit"]["files"]) == ("few_fit", 1, 4)
    assert not app.state.album_web_page_repository.chosen and app.state.album_page_requests.kept[0]["page"]["added_by"] == "pasted"

    assert _paste(app, text, confirmed=True)[1]["status"] == "saved"
    page = app.state.album_web_page_repository.chosen[0]["page"]
    assert page["pairs_wait"] and page["added_by"] == "pasted"


def test_a_paste_needs_a_public_address_and_is_bounded():
    app = _page_app("")
    assert _paste(app, "1. Dawn 3:20", url="http://localhost/a")[0] == _paste(app, "x", url="not an address")[0] == 422
    assert _paste(app, None)[0] == _paste(app, "x", confirmed="yes")[0] == _paste(app, "x", more=1)[0] == 400
    assert _paste(app, "x" * 2_100_000)[0] == 413
    assert not app.state.album_web_page_repository.chosen


def test_a_tag_source_is_shown_with_what_differs_and_saved_with_its_corrections_approved():
    app = _page_app("")
    resources, corrections = app.state.album_connected_resources, app.state.album_tag_source_corrections
    path = f"{PATH}/web-page/tag-source"

    status, shown = request(app, "GET", f"{path}?album_key=ark&source=discogs&reference=12")
    assert status == 200 and shown == {"can": True, "reason": None, "fit": {"files": 4, "same": 3, "by_title": 0, "apart": [], "apart_count": 0, "listed": 5}}
    assert not resources.chosen and not corrections.calls

    assert request(app, "PUT", path, json_body={"album_key": "ark", "source": "discogs", "reference": "12"}) == (200, {"status": "saved", "approved": 1})
    chosen = resources.chosen[0]
    assert (chosen["library_id"], chosen["album_key"], chosen["source"], chosen["reference"], chosen["account_id"]) == (3, "ark", "discogs", "12", 7)
    # The album is compared at once; the waiting tag changes are approved, the artist's rename is not.
    assert corrections.calls[0] == ("refresh", [41])
    assert corrections.calls[1][:3] == ("decide", "approved", ("pending",)) and corrections.calls[1][4] == 7
    assert [(row["field"], row["track_number"]) for row in corrections.calls[1][3]] == [("title", 2)]


def test_a_plain_link_cannot_be_the_tag_source():
    app = _page_app("")
    path = f"{PATH}/web-page/tag-source"
    from urllib.parse import quote

    status, shown = request(app, "GET", f"{path}?album_key=ark&source=web&reference={quote(LINK, safe='')}")
    assert status == 200 and shown == {"can": False, "reason": "This resource has no track list, so tags cannot be taken from it.", "fit": None}
    assert request(app, "PUT", path, json_body={"album_key": "ark", "source": "web", "reference": LINK})[0] == 422
    assert request(app, "PUT", path, json_body={"album_key": "ark", "source": "web", "reference": "gone"})[0] == 404
    assert request(app, "PUT", path, json_body={"album_key": "ark", "source": "spotify", "reference": "1"})[0] == 400
    assert not app.state.album_connected_resources.chosen and not app.state.album_tag_source_corrections.calls


@pytest.mark.parametrize("body", [{"reference": RELEASE}, {"clear": True}], ids=["a release", "cleared"])
def test_a_save_starts_the_edits_queues_comparison_and_a_save_that_wrote_nothing_does_not(monkeypatch, body):
    """Without it, the release's changes are listed only after the next tag save, scan or restart."""
    from music_app.services import library_browse_postgres

    started = []
    monkeypatch.setattr(library_browse_postgres, "schedule_musicbrainz_correction_refresh", started.append)
    for saved in ("changed", "not_found", "fail", "unchanged", "saved"):
        app = _app(Repository(saved=saved))
        app.state.config = {**app.state.config, "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/save"}
        monkeypatch.setattr("music_app.services.gallery_projection_postgres.queue_journaled_relation_drain", lambda _config: None)
        request(app, "PUT", PATH, json_body={"album_key": "ark", "revision": "r1", **body})
        assert started == (["postgresql://album_haven_app@localhost/save"] if saved == "saved" else [])
