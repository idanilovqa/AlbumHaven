"""The edition's Combine through its route: the preview moves nothing; confirming moves the files and hands each
album's tag saves to the Edits Queue writer's task as one job the client follows; nothing moves while another
Combine still writes its tags or where no writer runs."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from music_app.routes import api_wave_a_asgi_routes as routes
from music_app.services.capabilities import capability_keys_for_roles
from tests.py.asgi_testing import decode_json, run_asgi_request
from tests.py.test_library_route_bounded_contracts import library_app  # noqa: F401 - fixture

_PATH = "/utilities/problematic-files/album-combine"
_BODY = {"album_key": "harbor field::tidal atlas (cd 1)", "keep_ref": "ref", "edition": True}
_UPDATES = [{"album_key": "a1", "title": "Tidal Atlas (CD 1)", "paths": ["K/01.flac"], "updates": {"K/01.flac": {}}},
            {"album_key": "a2", "title": "Tidal Atlas (CD 2)", "paths": ["K/2-01.flac"], "updates": {"K/2-01.flac": {}}}]


class _Service:
    def __init__(self, calls):
        self.calls = calls
        self.rating_choices = getattr(calls, "rating_choices", [])

    refusal = None

    def combine_edition(self, *, library_id, album_key, keep_ref, preview=False, account_id=None,
                        rating_choice=None):
        self.calls.append(("combine_edition", album_key, keep_ref, preview))
        self.rating_choices.append((account_id, rating_choice))
        if _Service.refusal is not None and rating_choice is None:
            raise _Service.refusal
        if preview:
            return {"title": "Tidal Atlas", "total_discs": 2, "moved": 2, "kept_folder": "K",
                    "discs": [{"disc_number": 1, "track_numbers": [1, 2]}]}
        return {"moved": 2, "kept_folders": [], "tag_updates": _UPDATES}


class _Writer:
    def __init__(self):
        self.jobs: list[dict] = []
        self.running = False

    def tag_job_running(self):
        return self.running

    def start_tag_job(self, *, actor_account_id, library_id, albums):
        self.jobs.append({"actor": actor_account_id, "library_id": library_id, "albums": albums})
        return {"id": "job-1", "running": True, "albums": len(albums), "saved": 0, "error": None}

    def tag_job(self, job_id):
        return {"id": job_id, "running": False, "albums": 2, "saved": 2, "error": None} if job_id == "job-1" else None


@pytest.fixture
def combine(library_app, monkeypatch):  # noqa: F811 - fixture
    class Calls(list):
        rating_choices: list[tuple] = []

    calls = Calls()
    calls.rating_choices = []
    scopes: list[object] = []
    monkeypatch.setattr(routes, "album_combine_service",
                        lambda _config, _policy, history_scope: scopes.append(history_scope) or _Service(calls))
    writer = _Writer()
    library_app.state.musicbrainz_corrections_writer = writer
    return SimpleNamespace(app=library_app, calls=calls, writer=writer, scopes=scopes,
                           rating_choices=calls.rating_choices)


def test_the_preview_answers_the_plan_and_starts_no_job(combine):
    status, _headers, body = run_asgi_request(combine.app, "POST", _PATH, json_body={**_BODY, "confirmed": False})
    assert status == 200
    assert decode_json(body)["preview"]["discs"] == [{"disc_number": 1, "track_numbers": [1, 2]}]
    assert combine.calls == [("combine_edition", _BODY["album_key"], "ref", True)] and combine.writer.jobs == []


def test_differently_rated_albums_answer_the_choice_and_the_choice_reaches_the_combine(combine, monkeypatch):
    from music_app.services.rating_choice import RatingChoiceRequired

    copies = [{"ref": "a1", "rating": 8}, {"ref": "a2", "rating": 6}]
    monkeypatch.setattr(_Service, "refusal", RatingChoiceRequired({
        "error": "rating_choice_required", "message": "These copies have different ratings. Choose the rating to keep.",
        "ratings_ref": "rc1.1.x", "copies": copies}))
    status, _headers, body = run_asgi_request(combine.app, "POST", _PATH, json_body={**_BODY, "confirmed": True})
    assert status == 409
    assert decode_json(body) == {"ok": False, "error": "rating_choice_required", "ratings_ref": "rc1.1.x",
                                 "message": "These copies have different ratings. Choose the rating to keep.",
                                 "copies": copies}
    assert combine.writer.jobs == [], "a tag job started without a rating"

    choice = {"copy_ref": "a2", "ratings_ref": "rc1.1.x"}
    status, _headers, _body = run_asgi_request(combine.app, "POST", _PATH,
                                               json_body={**_BODY, "confirmed": True, "rating_choice": choice})
    assert status == 200
    account, sent = combine.rating_choices[-1]
    assert sent == choice and account == combine.writer.jobs[0]["actor"]


def test_confirming_moves_then_hands_every_albums_tags_to_one_job(combine):
    status, _headers, body = run_asgi_request(combine.app, "POST", _PATH, json_body={**_BODY, "confirmed": True})
    assert status == 200
    assert decode_json(body) == {"ok": True, "moved": 2, "kept_folder_count": 0, "tags_job": "job-1"}
    assert combine.calls == [("combine_edition", _BODY["album_key"], "ref", False)]
    [job] = combine.writer.jobs
    assert job["albums"] == _UPDATES
    [scope] = combine.scopes
    assert (scope.origin_kind, scope.library_id, scope.account_id) == ("request", job["library_id"], job["actor"]), \
        "the moves reach Log History under the request's library and actor"

    status, _headers, body = run_asgi_request(combine.app, "GET", "/utilities/album-combine-tags/job-1")
    assert status == 200 and decode_json(body)["saved"] == 2
    status, _headers, _body = run_asgi_request(combine.app, "GET", "/utilities/album-combine-tags/other")
    assert status == 404


@pytest.mark.parametrize("case", ["still-writing", "no-writer"])
def test_nothing_moves_while_tags_are_written_or_where_no_writer_runs(combine, case):
    if case == "still-writing":
        combine.writer.running = True
    else:
        combine.app.state.musicbrainz_corrections_writer = None
    status, _headers, body = run_asgi_request(combine.app, "POST", _PATH, json_body={**_BODY, "confirmed": True})
    assert status == 409 and decode_json(body)["error"]
    assert combine.calls == [] and combine.writer.jobs == []


# Combine moves files: only the owner preset's library.files.move (with Edit Tags for the renames) may run it, on
# the web or the desktop, never on a phone or TV.
# Moving takes the Owner role itself: a grant of its own, without the role, moves nothing.
_MOVER = (*capability_keys_for_roles(["owner"]), "library.files.move", "library.files.edit_tags", "capability.admin")


def _app_as(actor, monkeypatch, calls):
    from tests.py.test_musicbrainz_enrichment_asgi import Service, app_for

    class Plain(_Service):
        def combine(self, **values):
            self.calls.append(("combine", values["album_key"]))
            return {"moved": 1, "kept_folders": []}

    monkeypatch.setattr(routes, "album_combine_service", lambda _config, _policy, _scope: Plain(calls))
    app = app_for(actor, Service())
    app.state.musicbrainz_corrections_writer = _Writer()
    return app


def test_combine_and_its_tag_job_need_the_move_permission():
    from music_app.services.private_route_boundary import private_action_for_route

    assert private_action_for_route("POST", _PATH) == "library.files.move"
    assert private_action_for_route("GET", "/utilities/album-combine-tags/{job_id}") == "library.files.move"


_PLAIN = {"album_key": "band::album", "keep_ref": "ref", "confirmed": True}


@pytest.mark.parametrize("body", [_PLAIN, {**_BODY, "confirmed": True}], ids=["one-album", "edition"])
def test_a_member_without_the_move_permission_is_refused_and_nothing_moves(monkeypatch, body):
    from tests.py.test_musicbrainz_enrichment_asgi import actor_with

    calls: list[tuple] = []
    member = actor_with("library.files.edit_tags", "library.inventory.manage", "capability.admin", owner=False)
    status, _headers, _body = run_asgi_request(_app_as(member, monkeypatch, calls), "POST", _PATH, json_body=body)
    assert status == 403 and calls == []


@pytest.mark.parametrize("body", [_PLAIN, {**_BODY, "confirmed": True}], ids=["one-album", "edition"])
def test_the_phone_app_is_refused_and_nothing_moves(monkeypatch, body):
    from tests.py.test_musicbrainz_enrichment_asgi import actor_with

    calls: list[tuple] = []
    app = _app_as(actor_with(*_MOVER), monkeypatch, calls)
    status, _headers, _body = run_asgi_request(app, "POST", _PATH, json_body=body,
                                               headers={"User-Agent": "AlbumHaven/1.0 (Linux; Android 15) Mobile"})
    assert status == 403 and calls == []


@pytest.mark.parametrize("surface", ["private_web", "desktop"])
@pytest.mark.parametrize("body", [_PLAIN, {**_BODY, "confirmed": True}], ids=["one-album", "edition"])
def test_the_owner_combines_on_the_web_and_the_desktop(monkeypatch, surface, body):
    from music_app.services import policy_asgi
    from tests.py.test_musicbrainz_enrichment_asgi import actor_with

    monkeypatch.setattr(policy_asgi, "client_surface_from_request", lambda _request: surface)
    calls: list[tuple] = []
    app = _app_as(actor_with(*_MOVER), monkeypatch, calls)
    status, _headers, payload = run_asgi_request(app, "POST", _PATH, json_body=body)
    assert status == 200, payload
    assert calls and calls[0][0] in {"combine", "combine_edition"}


def test_one_albums_folders_rated_differently_answer_the_choice_and_the_choice_reaches_the_combine(monkeypatch):
    from music_app.services.rating_choice import RatingChoiceRequired
    from tests.py.test_musicbrainz_enrichment_asgi import Service, actor_with, app_for

    received = []
    refusal = RatingChoiceRequired({"error": "rating_choice_required", "ratings_ref": "rc1.1.x",
                                    "message": "These copies have different ratings. Choose the rating to keep.",
                                    "copies": [{"ref": "copy-0", "rating": 8}, {"ref": "copy-1", "rating": 6}]})

    class Plain(_Service):
        def combine(self, **values):
            received.append(values)
            if values.get("rating_choice") is None:
                raise refusal
            return {"moved": 2, "kept_folders": []}

    monkeypatch.setattr(routes, "album_combine_service", lambda _config, _policy, _scope: Plain([]))
    actor = actor_with(*_MOVER)
    app = app_for(actor, Service())
    app.state.musicbrainz_corrections_writer = _Writer()
    status, _headers, body = run_asgi_request(app, "POST", _PATH, json_body=_PLAIN)
    assert status == 409 and decode_json(body)["error"] == "rating_choice_required"

    choice = {"copy_ref": "copy-1", "ratings_ref": "rc1.1.x"}
    status, _headers, _body = run_asgi_request(app, "POST", _PATH, json_body={**_PLAIN, "rating_choice": choice})
    assert status == 200
    assert received[-1]["rating_choice"] == choice and received[-1]["account_id"] == actor.account_id


def test_an_editions_rating_choice_names_each_cover_by_its_reference_never_its_path(monkeypatch):
    """The refusal's copies carry each album's cover_path; the 409 leaves through the response boundary, which
    names a cover by its reference, and a missing cover stays null."""
    from music_app.services.rating_choice import RatingChoiceRequired
    from tests.py.test_musicbrainz_enrichment_asgi import Service, actor_with, app_for

    cover = "C:\\Library\\Harbor Field\\Tidal Atlas (CD 1)\\cover.jpg"

    class Store:
        def __init__(self):
            self.asked = []

        def references_for(self, library, wanted):
            self.asked.append(sorted(wanted))
            return {path: "cref-first" for path in wanted if path == cover}

        def paths_for(self, library, references):
            return {}

    class Edition(_Service):
        def combine_edition(self, **values):
            raise RatingChoiceRequired({
                "error": "rating_choice_required", "ratings_ref": "rc1.1.x",
                "message": "These copies have different ratings. Choose the rating to keep.",
                "copies": [{"ref": "a", "rating": 8, "album": "Tidal Atlas (CD 1)", "cover_path": cover},
                           {"ref": "b", "rating": 6, "album": "Tidal Atlas (CD 2)", "cover_path": None}]})

    monkeypatch.setattr(routes, "album_combine_service", lambda _config, _policy, _scope: Edition([]))
    app = app_for(actor_with(*_MOVER), Service())
    app.state.musicbrainz_corrections_writer = _Writer()
    store = Store()
    app.state.cover_reference_store = store
    status, _headers, body = run_asgi_request(app, "POST", _PATH, json_body={**_PLAIN, "edition": True})

    assert status == 409
    payload = decode_json(body)
    assert [(copy.get("cover_ref"), "cover_path" in copy) for copy in payload["copies"]] == [
        ("cref-first", False), (None, False)]
    assert "Library" not in body.decode("utf-8"), "a disk path left in the answer"
    assert store.asked, "the 409 did not pass through the cover boundary"
