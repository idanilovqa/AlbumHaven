"""The contribution routes: who may use them, what a request may ask, and how each refusal reads."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from music_app.services.capabilities import CAPABILITY_KEYS, ROLE_PRESETS, capability_keys_for_roles
from music_app.services.capability_ui import ACTION_SELECTORS, UTILITY_TAB_ACTIONS, build_capability_ui
from music_app.services.musicbrainz_contributions_postgres import KINDS
from music_app.services.private_route_boundary import private_action_for_route
from tests.py.test_musicbrainz_contributions import BAND, PAIR, _album
from tests.py.test_musicbrainz_enrichment_asgi import actor_with, app_for
from tests.py.test_musicbrainz_info_policy import REVIEW, _allowed, _grant
from tests.py.test_musicbrainz_lookup_asgi import request, run_asgi_request

MANAGE = "library.musicbrainz_contributions.manage"
LOOK_UP = "catalogue.enrichment.request"
VIEW = _grant("capability.view")
ROOT = "/api/contributions"
ITEM = {"id": 9, "kind": "add_release", "title": "Quiet Tide", "artist": "Lantern Choir", "state": "new", "state_at": None,
        "view": "open", "chosen_fields": None, "library_id": 1, "sort_title": "quiet tide", "target_mbid": None}
SHOWN = {**{field: ITEM[field] for field in ("id", "kind", "title", "artist", "state", "state_at", "view")}, "returned_mbid": None}
KEY, MADE = "33333333-3333-4333-8333-333333333333", "22222222-2222-4222-8222-222222222222"


class Repository:
    def __init__(self, item=ITEM, error=None):
        self.item, self.error, self.calls = item, error, []

    def _answer(self, name, values, answer):
        self.calls.append((name, values))
        if self.error:
            raise self.error
        return answer

    def page(self, **values):
        return self._answer("page", values, {"items": [self.item], "next": {"title": "quiet tide", "id": 9},
                                             "counts": {"add_release": 1}, "filling": {"done": 2, "total": 5}})

    def about(self, **values):
        return self._answer("about", values, [self.item])

    def load(self, **values):
        return self._answer("load", values, (self.item, _album()) if self.item else None)

    def relationship(self, *pair):
        return self._answer("relationship", pair, self.item and PAIR)

    def save_state(self, **values):
        return self._answer("save_state", values, self.item)

    def save_returned(self, **values):
        return self._answer("save_returned", values, self.item)


def _app(repository, actor=None):
    app = app_for(actor or actor_with("capability.view", owner=False), None)
    app.state.musicbrainz_contributions_repository = repository
    return app


def _ask(repository, method, path, *, actor=None, **more):
    return request(_app(repository, actor), method, path, **more)


def test_everyone_who_sees_the_library_contributes_and_no_stranger_or_device_app_does():
    routes = [("GET", ROOT), ("GET", f"{ROOT}/about"), ("GET", ROOT + "/{item_id}"), ("PUT", ROOT + "/{item_id}/state"),
              ("GET", ROOT + "/{item_id}/returned/{return_key}"), ("GET", ROOT + "/relationships/{pair}")]
    assert {private_action_for_route(*route) for route in routes} == {MANAGE}
    assert _allowed(bootstrap=True, primary=True, action=MANAGE)
    for role in ROLE_PRESETS:
        assert _allowed(*map(_grant, capability_keys_for_roles([role])), action=MANAGE), role
    # A grant from before the presets.
    assert _allowed(_grant("library.browse.read"), action=MANAGE)
    assert not _allowed(action=MANAGE) and not _allowed(_grant("capability.view", 24), action=MANAGE, member_of=24)
    assert [_allowed(VIEW, action=MANAGE, surface=surface) for surface in ("private_web", "desktop", "mobile", "tv")] == [
        True, True, False, False]
    assert MANAGE not in CAPABILITY_KEYS
    assert UTILITY_TAB_ACTIONS["contributions"] == MANAGE
    assert ACTION_SELECTORS[MANAGE] == ("[data-contribute]",)


def test_contributing_gives_a_viewer_no_other_right_over_the_library():
    for action in (REVIEW, LOOK_UP, "library.problems.read", "library.files.edit_tags", "library.settings.read",
                   "library.artist_subsections.manage", "library.album_identity.edit"):
        assert not _allowed(VIEW, action=action), action
    ui = build_capability_ui({MANAGE: True}, "private_web")
    assert ui["available_tabs"] == ["contributions"]


def test_only_a_user_who_may_start_lookups_starts_them_by_contributing():
    owner, viewer = actor_with(MANAGE, LOOK_UP), actor_with("capability.view", owner=False)
    for actor, expected in ((owner, True), (viewer, False)):
        repository = Repository()
        assert _ask(repository, "PUT", f"{ROOT}/9/state", json_body={"state": "submitted"}, actor=actor)[0] == 200
        run_asgi_request(_app(repository, actor), "GET", f"{ROOT}/9/returned/{KEY}", query={"release_mbid": MADE})
        assert [(name, values["may_look_up"], values["account_id"]) for name, values in repository.calls] == [
            ("save_state", expected, 7), ("save_returned", expected, 7)]


def test_the_list_is_read_by_view_kind_and_place():
    repository = Repository()
    status, body = _ask(repository, "GET", f"{ROOT}?view=submitted&kind=aliases&after_title=quiet%20tide&after_id=9"
                                                f"&q=%D0%A2%D0%B8%D1%85&q_kinds=aliases,add_release")
    assert (status, body) == (200, {"items": [SHOWN], "next": {"title": "quiet tide", "id": 9},
                                    "counts": {"add_release": 1}, "filling": {"done": 2, "total": 5},
                                    "most_counted": 1000})
    assert repository.calls == [("page", {"account_id": 7, "view": "submitted", "kinds": ["aliases"], "after": ("quiet tide", 9),
                                          "search": "Тих", "search_kinds": ["aliases", "add_release"]})]


@pytest.mark.parametrize("query", ["view=hidden", "view=dismissed", "kind=other", "after_id=1", "after_title=x", "after_title=x&after_id=0",
                                   f"after_title={'x' * 601}&after_id=1", f"q={'x' * 201}", "q_kinds=other",
                                   "q_kinds=aliases,nothing"])
def test_a_malformed_list_request_never_reaches_the_database(query):
    repository = Repository()
    assert _ask(repository, "GET", f"{ROOT}?{query}")[0] == 400
    assert repository.calls == []


def test_one_album_or_artist_of_problematic_files_is_named():
    repository = Repository()
    assert _ask(repository, "GET", f"{ROOT}/about?album_key=x") == (200, {"items": [SHOWN]})
    assert _ask(repository, "GET", f"{ROOT}/about?local_artist_id=4")[0] == 200
    assert [values for _name, values in repository.calls] == [
        {"account_id": 7, "by": "album_key", "value": "x"}, {"account_id": 7, "by": "local_artist_id", "value": 4}]
    # A track or an artist's name is no longer asked about: only Problematic Files opens this.
    for query in ("", "?local_artist_id=4&album_key=x", "?local_artist_id=-1", "?album_key=", "?track_id=4", "?artist=Lantern"):
        assert _ask(repository, "GET", f"{ROOT}/about{query}")[0] == 400


def test_a_draft_comes_with_its_item_and_its_form_goes_only_to_musicbrainz():
    status, body = _ask(Repository(), "GET", f"{ROOT}/9")
    assert status == 200 and {field: body[field] for field in SHOWN} == SHOWN
    assert body["draft"]["form"]["url"] == "https://musicbrainz.org/release/add"
    assert "year" in body
    assert _ask(Repository(item=None), "GET", f"{ROOT}/9")[0] == 404
    assert _ask(Repository(), "GET", f"{ROOT}/0")[0] == 404


def test_a_missing_relationship_comes_with_its_draft_to_the_library_owner_alone():
    repository, owner = Repository(), actor_with("capability.view")
    status, body = _ask(repository, "GET", f"{ROOT}/relationships/90:82", actor=owner)
    assert status == 200 and repository.calls == [("relationship", (90, 82))]
    assert (body["id"], body["kind"], body["title"]) == ("90:82", "artist_relationship", "Tidewater")
    assert body["draft"]["form"]["url"] == f"https://musicbrainz.org/artist/{BAND}/edit"
    # Held back, or on MusicBrainz by now.
    assert _ask(Repository(item=None), "GET", f"{ROOT}/relationships/90:82", actor=owner)[0] == 404
    untouched = Repository()
    assert _ask(untouched, "GET", f"{ROOT}/relationships/90:82")[0] == 404, "not the library's owner"
    for pair in ("90", "0:82", "90:x", "90:82:1", f"{'9' * 19}:82"):
        assert _ask(untouched, "GET", f"{ROOT}/relationships/{pair}", actor=owner)[0] == 404, pair
    assert untouched.calls == []


def test_what_the_user_did_is_kept_for_their_account():
    repository = Repository(item={**ITEM, "state": "submitted", "state_at": datetime(2026, 12, 22, tzinfo=timezone.utc)})
    status, body = _ask(repository, "PUT", f"{ROOT}/9/state", json_body={"state": "submitted", "fields": ["title"]})
    assert (status, body["state"]) == (200, "submitted")
    (_name, values), = repository.calls
    assert (values["item_id"], values["state"], values["fields"]) == (9, "submitted", ["title"]) and values["account_id"]


def test_an_opened_release_form_leaves_its_return_key_and_no_other_state_takes_one():
    repository = Repository()
    assert _ask(repository, "PUT", f"{ROOT}/9/state", json_body={"state": "opened", "return_key": KEY})[0] == 200
    assert repository.calls[0][1]["return_key"] == KEY
    for body in ({"state": "submitted", "return_key": KEY}, {"state": "dismissed"}, {"state": "opened", "return_key": "key"},
                 {"state": "opened", "return_key": "{" + KEY + "}"}, {"state": "opened", "return_key": 7}):
        assert _ask(repository, "PUT", f"{ROOT}/9/state", json_body=body)[0] == 400
    assert len(repository.calls) == 1


def test_the_release_musicbrainz_made_comes_back_by_the_keyed_address_and_the_browser_goes_on_to_it():
    repository = Repository(item={**ITEM, "state": "submitted", "returned_mbid": MADE})
    status, headers, _body = run_asgi_request(_app(repository), "GET", f"{ROOT}/9/returned/{KEY}", query={"release_mbid": MADE})
    assert status == 303 and {name.lower(): value for name, value in headers.items()}["location"] == f"https://musicbrainz.org/release/{MADE}"
    (name, values), = repository.calls
    assert name == "save_returned" and (values["item_id"], values["return_key"], values["release_mbid"]) == (9, KEY, MADE)
    assert values["account_id"]


@pytest.mark.parametrize("path", [f"{ROOT}/9/returned/{KEY}", f"{ROOT}/9/returned/{KEY}?release_mbid=x",
                                  f"{ROOT}/9/returned/{KEY}?release_mbid=https://example.org/",
                                  f"{ROOT}/9/returned/key?release_mbid={MADE}"])
def test_a_return_without_a_key_or_a_release_id_stores_nothing_and_leads_nowhere(path):
    repository = Repository()
    assert _ask(repository, "GET", path)[0] == 400
    assert repository.calls == []


def test_a_used_or_foreign_return_key_stores_nothing_and_still_ends_on_the_release():
    status, headers, _body = run_asgi_request(_app(Repository(item=None)), "GET", f"{ROOT}/9/returned/{KEY}", query={"release_mbid": MADE})
    assert (status, {name.lower(): value for name, value in headers.items()}["location"]) == (
        303, f"https://musicbrainz.org/release/{MADE}")


@pytest.mark.parametrize("body", [{}, {"state": "applied"}, {"state": ["new"]}, {"state": "opened", "fields": "title"},
                                  {"state": "opened", "fields": [1]}, {"state": "opened", "fields": [""]},
                                  {"state": "opened", "fields": ["x"] * 2001}, {"state": "new", "more": 1}])
def test_a_malformed_state_is_refused_before_the_database(body):
    repository = Repository()
    assert _ask(repository, "PUT", f"{ROOT}/9/state", json_body=body)[0] == 400
    assert repository.calls == []


def test_a_failed_read_names_no_cause():
    status, body = _ask(Repository(error=RuntimeError("Quiet Tide")), "GET", ROOT)
    assert status == 503 and "Quiet" not in str(body)
    # The way back from MusicBrainz does not pass a failure off as a release that was kept.
    assert _ask(Repository(error=RuntimeError("Quiet Tide")), "GET", f"{ROOT}/9/returned/{KEY}?release_mbid={MADE}")[0] == 503


def test_every_kind_has_its_words_on_the_page():
    source = (Path(__file__).parents[2] / "music_app/static/js/runtime/musicbrainz-contributions.js").read_text(encoding="utf-8")
    for kind in KINDS:
        assert f"\n  {kind}: [" in source
