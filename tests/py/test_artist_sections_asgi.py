"""The section editor's two routes: who may save, what a request may hold, and how each refusal reads."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from music_app.routes import artist_sections_asgi as routes
from music_app.services.album_types_postgres import ALBUM_TYPES
from music_app.services.artist_subsections_postgres import PARENT_SECTIONS
from music_app.services.capabilities import CAPABILITY_KEYS, ROLE_PRESETS, client_allows_action
from music_app.services.capability_ui import ACTION_SELECTORS, UI_ACTIONS
from music_app.services.private_route_boundary import private_action_for_route
from tests.py.asgi_testing import run_asgi_request
from tests.py.test_musicbrainz_enrichment_asgi import actor_with, app_for
from tests.py.test_musicbrainz_info_policy import ADMIN, LIBRARY, REVIEW, _allowed, _grant
from tests.py.test_musicbrainz_lookup_asgi import request

MANAGE = "library.artist_subsections.manage"
SECTIONS, TYPES = "/api/library/artist-sections", "/api/library/album-types"
LAYOUT = {"artist_id": 7, "revision": 4, "sections": [{"id": 1, "parent": "live", "name": "Radio"}], "albums": {}}
BODY = {"artist_id": 7, "revision": 3, "sections": [{"id": 1, "parent": "live", "name": " Radio   nights "},
                                                    {"id": "new-1", "parent": "studio_ep", "name": "Early"}],
        "albums": {"mb:one": "new-1", "mb:two": None}}


@pytest.fixture
def saves(monkeypatch):
    calls = []
    answers = {"layout": (True, LAYOUT), "types": {"record": {"type_key": "live"}}}

    def answer(name):
        def save(_config, *args, **values):
            calls.append((args, values))
            if isinstance(answers[name], Exception):
                raise answers[name]
            return answers[name]
        return save

    monkeypatch.setattr(routes, "save_layout", answer("layout"))
    monkeypatch.setattr(routes, "choose_album_types", answer("types"))
    return calls, answers


def _put(path, body, actor=None):
    return request(app_for(actor or actor_with(REVIEW), None), "PUT", path, json_body=body)


def test_the_owner_and_an_administrator_manage_sections_and_no_member_does():
    assert [private_action_for_route("PUT", path) for path in (SECTIONS, TYPES)] == [MANAGE, MANAGE]
    assert _allowed(bootstrap=True, primary=True, action=MANAGE)
    assert _allowed(ADMIN, action=MANAGE)
    assert not _allowed(action=MANAGE)
    assert not _allowed(_grant(REVIEW), action=MANAGE)
    assert not _allowed(_grant("capability.admin", LIBRARY + 1), member_of=LIBRARY + 1, action=MANAGE)
    assert [_allowed(ADMIN, action=MANAGE, surface=surface) for surface in ("private_web", "desktop", "mobile", "tv")] == [
        True, True, True, False]
    assert MANAGE not in CAPABILITY_KEYS and not any(MANAGE in keys for keys in ROLE_PRESETS.values())
    assert ACTION_SELECTORS[MANAGE] == (
        "[data-gallery-customize]", "[data-gallery-fix-types]", "[data-choose-album-type]")


PHONE_BROWSERS = {
    "android-browser": {"User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
                                      "Chrome/126.0.0.0 Mobile Safari/537.36", "Sec-CH-UA-Mobile": "?1"},
    "iphone-browser": {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
                                     "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"},
}
APPS_AND_TV = {
    "android-app": {"User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 8 Build/AP2A; wv) AppleWebKit/537.36 "
                                  "(KHTML, like Gecko) Version/4.0 Chrome/126.0.0.0 Mobile Safari/537.36"},
    "named-app": {"X-Album-Haven-Client-Surface": "mobile"},
    "tv": {"User-Agent": "Mozilla/5.0 (SMART-TV; Linux; Tizen 7.0) AppleWebKit/537.36"},
}


@pytest.mark.parametrize("headers", PHONE_BROWSERS.values(), ids=PHONE_BROWSERS)
@pytest.mark.parametrize("path,body", [(SECTIONS, BODY), (TYPES, {"albums": {"k1": "live"}})])
def test_a_phone_s_browser_saves_sections_and_types(saves, headers, path, body):
    calls, _answers = saves
    status, _headers, _body = run_asgi_request(app_for(actor_with(REVIEW), None), "PUT", path, json_body=body,
                                               headers=headers)
    assert status == 200 and len(calls) == 1


@pytest.mark.parametrize("headers", APPS_AND_TV.values(), ids=APPS_AND_TV)
@pytest.mark.parametrize("path,body", [(SECTIONS, BODY), (TYPES, {"albums": {"k1": "live"}})])
def test_the_phone_app_and_a_tv_are_refused_and_nothing_is_saved(saves, headers, path, body):
    calls, _answers = saves
    status, _headers, _body = run_asgi_request(app_for(actor_with(REVIEW), None), "PUT", path, json_body=body,
                                               headers=headers)
    assert status == 403 and calls == []


def test_a_phone_keeps_every_other_refusal_it_had():
    refused = {action for action in UI_ACTIONS
               if client_allows_action(action, "private_web", administrator=True)
               and not client_allows_action(action, "mobile", administrator=True)}
    assert refused == {
        "capability.create_loop", "capability.delete", "capability.edit", "capability.move", "library.covers.delete",
        "library.files.edit_tags", "library.files.move", "library.inventory.manage", "library.loops.create",
        "library.loops.delete", "library.loops.reorder", "library.musicbrainz_contributions.manage"}


@pytest.mark.parametrize("headers,shown", [(headers, True) for headers in PHONE_BROWSERS.values()]
                         + [(headers, False) for headers in APPS_AND_TV.values()], ids=[*PHONE_BROWSERS, *APPS_AND_TV])
def test_the_page_shows_customize_and_fix_exactly_where_the_server_lets_them_save(monkeypatch, headers, shown):
    from types import SimpleNamespace

    from music_app.services import policy_asgi
    from music_app.services.policy import RequestOrigin
    from music_app.services.policy_asgi import allowed_actions_for_request

    monkeypatch.setattr(policy_asgi, "_request_origin", lambda _request: RequestOrigin("network", "privacy-key"))

    request = SimpleNamespace(
        headers={name.lower(): value for name, value in headers.items()}, scope={}, url=SimpleNamespace(hostname="testserver"),
        client=SimpleNamespace(host="testclient"), state=SimpleNamespace(current_actor=actor_with(REVIEW)),
        app=SimpleNamespace(state=SimpleNamespace(policy_evaluator=None, policy_constraint_resolver=None, config={})))
    assert allowed_actions_for_request(request, [MANAGE]).as_payload().get(MANAGE, False) is shown


def test_the_page_lists_the_types_and_sections_the_server_knows():
    source = (Path(routes.__file__).parents[1] / "static/js/runtime/gallery-album-types.js").read_text(encoding="utf-8")
    types = dict(re.findall(r"\{ key: '(\w+)', label: '[^']+',(?: section: '(\w+)',)? title:", source))
    assert set(types) == ALBUM_TYPES | {"unknown"}
    assert {section or key for key, section in types.items()} == PARENT_SECTIONS | {"unknown"}


def test_a_layout_is_saved_with_clean_names_for_the_session_s_account(saves):
    calls, _answers = saves
    assert _put(SECTIONS, BODY) == (200, {"artist_sections": LAYOUT})
    (_args, values), = calls
    assert values["account_id"]
    assert (values["artist_id"], values["revision"], values["albums"]) == (7, 3, BODY["albums"])
    assert [section["name"] for section in values["sections"]] == ["Radio nights", "Early"]


@pytest.mark.parametrize("change", [
    {"artist_id": "7"}, {"artist_id": True}, {"revision": -1}, {"revision": None}, {"sections": {}}, {"albums": []},
    {"sections": [{"id": 1, "parent": "unknown", "name": "x"}]}, {"sections": [{"id": 1, "parent": [], "name": "x"}]},
    {"sections": [{"id": 1, "parent": "live", "name": "  "}]}, {"sections": [{"id": 1, "parent": "live", "name": "x" * 81}]},
    {"sections": [{"id": 1, "parent": "live", "name": "a\u0000b"}]},
    {"sections": [{"id": 1, "parent": "live", "name": "x"}, {"id": 1, "parent": "live", "name": "y"}]},
    {"sections": [{"id": 1, "parent": "live", "name": "x"}, {"id": 2, "parent": "live", "name": "X "}]},
    {"albums": {"mb:one": 99}}, {"albums": {"mb:one": [1]}}, {"albums": {"": None}}, {"extra": 1},
    {"albums": {"mb:one": True}}, {"revision": False}, {"revision": 3.0},
    {"sections": [{"id": f"n{number}", "parent": "live", "name": f"n{number}"} for number in range(101)]},
])
def test_a_malformed_layout_is_refused_before_the_database(saves, change):
    calls, _answers = saves
    assert _put(SECTIONS, {**BODY, **change})[0] == 400
    assert calls == []


@pytest.mark.parametrize("answer,status,body", [
    ((False, LAYOUT), 409, {"detail": "Someone else changed this artist's sections.", "artist_sections": LAYOUT}),
    ((False, None), 404, {"detail": "Artist was not found."}),
    (routes.LayoutRejected("Not there.", ["mb:one"]), 422, {"detail": "Not there.", "release_keys": ["mb:one"]}),
    (RuntimeError("secret"), 503, {"detail": "The change could not be saved. Try again shortly."}),
])
def test_an_unsaved_layout_says_why(saves, answer, status, body):
    saves[1]["layout"] = answer
    assert _put(SECTIONS, BODY) == (status, body)


@pytest.mark.parametrize("path,body,name", [(SECTIONS, BODY, "layout"), (TYPES, {"albums": {"k1": "live"}}, "types")])
def test_a_failed_save_is_logged_with_its_kind_and_none_of_its_text(saves, caplog, path, body, name):
    saves[1][name] = RuntimeError("secret")
    with caplog.at_level("WARNING"):
        assert _put(path, body)[0] == 503
    assert "RuntimeError" in caplog.text and "secret" not in caplog.text


def test_types_are_saved_or_taken_back(saves):
    calls, answers = saves
    choices = {"record": "live", "other": None}
    assert _put(TYPES, {"albums": choices}) == (200, {"albums": answers["types"]})
    assert calls[0][0] == (choices,) and calls[0][1]["account_id"]
    answers["types"] = None
    assert _put(TYPES, {"albums": choices})[0] == 409
    answers["types"] = RuntimeError("secret")
    assert _put(TYPES, {"albums": choices})[0] == 503


@pytest.mark.parametrize("body", [None, {}, {"albums": {}}, {"albums": {"record": "unknown"}}, {"albums": {"record": 4}},
                                  {"albums": {"": "live"}}, {"albums": ["record"]}, {"albums": {"record": "live"}, "x": 1}])
def test_malformed_types_are_refused(saves, body):
    assert _put(TYPES, body)[0] == 400
    assert saves[0] == []


def test_without_the_capability_nothing_is_saved(saves):
    member = actor_with(REVIEW, owner=False)
    assert (_put(SECTIONS, BODY, member)[0], _put(TYPES, {"albums": {"record": "live"}}, member)[0]) == (403, 403)
    assert saves[0] == []
