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
CONTEXT = {"album": {"title": "Harbour Lights", "year": 1998, "tracks": LOCAL}, "current": None}


class Repository:
    def __init__(self, *, saved="saved", known=True, context=CONTEXT):
        self.saved, self.known, self.context, self.calls = saved, known, context, []

    def read(self, **values):
        self.calls.append(("read", values))
        return self.context and {"album": {"album_key": values["album_key"]}, "revision": "r1", "suggestions": []}

    def verify_context(self, **values):
        self.calls.append(("context", values))
        return self.context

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
    app.state.musicbrainz_album_info_repository = repository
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
    assert repository.calls == [("read", {"album_key": "ark", "actor_account_id": 7})]
    assert client.calls == []


def test_verify_answers_the_artist_line_and_tracklist_and_writes_nothing():
    repository = Repository()
    status, payload = request(_app(repository), "POST", f"{PATH}/verify",
                              json_body={"album_key": "ark", "reference": RELEASE})

    assert status == 200
    assert (payload["status"], payload["entity"], payload["release_mbid"]) == ("ok", "release", RELEASE)
    assert payload["artist_line"] == {"case": "will_belong", "previous": None}
    assert payload["tracklist"]["agrees"] is True
    assert [name for name, _values in repository.calls] == ["context"]


def test_verify_says_whether_another_artists_release_would_move_the_album():
    other = {"artist_mbid": "0e2e0001-0000-4000-8000-0000000000aa", "name": "Harbourline (UK)"}

    def line(tracks):
        repository = Repository(context={"album": {**CONTEXT["album"], "tracks": tracks}, "current": other})
        return request(_app(repository), "POST", f"{PATH}/verify",
                       json_body={"album_key": "ark", "reference": RELEASE})[1]["artist_line"]

    assert line(LOCAL) == {"case": "will_change", "previous": other}
    unlike = [{**track, "title": f"Another Song {number}", "duration_seconds": 900 + number}
              for number, track in enumerate(LOCAL)]
    assert line(unlike) == {"case": "stays", "previous": other}, "stored, and the album stays where it is"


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
