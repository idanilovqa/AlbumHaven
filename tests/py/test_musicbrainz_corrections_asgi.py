"""Routes and Problematic Files rows for MusicBrainz data corrections (Delivery 2, S4)."""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from music_app.routes.musicbrainz_corrections_asgi import (
    project_correction_into_problematic_detail,
    project_correction_problems_into_problematic_files,
)
from music_app.services.edits_queue_states import choices, queue_filter
from music_app.services.capabilities import capability_keys_for_roles
from music_app.services.private_route_boundary import private_action_for_route
from tests.py.asgi_testing import collect_route_paths
from tests.py.test_musicbrainz_enrichment_asgi import actor_with, app_for
from tests.py.test_musicbrainz_lookup_asgi import Service as LookupService
from tests.py.test_musicbrainz_lookup_asgi import request

RELEASE = "6f3c2a1e-0000-4000-8000-0000000c0de1"
NOW = datetime(2026, 11, 16, 10, 20, tzinfo=timezone.utc)
ROUTES = [
    ("/api/musicbrainz/corrections/albums", "GET", "library.problems.read"),
    ("/api/musicbrainz/corrections", "GET", "library.problems.read"),
    ("/api/musicbrainz/corrections/edits", "GET", "library.problems.read"),
    ("/api/musicbrainz/corrections/edits/filter", "GET", "library.problems.read"),
    ("/api/musicbrainz/corrections/edits/{kind}", "GET", "library.problems.read"),
    ("/api/musicbrainz/corrections/rows/{action}", "POST", "library.metadata_matches.review"),
    ("/api/musicbrainz/corrections/rows/run", "GET", "library.problems.read"),
    ("/api/musicbrainz/corrections/clear-applied", "POST", "library.metadata_matches.review"),
    ("/api/musicbrainz/corrections/settings", "PUT", "library.metadata_matches.review"),
    ("/api/musicbrainz/corrections/move-target", "PUT", "library.files.move"),
    ("/api/musicbrainz/corrections/split-plan", "GET", "library.problems.read"),
    ("/api/musicbrainz/corrections/convert-plan", "GET", "library.problems.read"),
    ("/api/musicbrainz/corrections/written-cue/undo", "POST", "library.files.edit_tags"),
    ("/api/musicbrainz/corrections/history/undo", "GET", "library.problems.read"),
    ("/api/musicbrainz/corrections/history/undo", "POST", "library.metadata_matches.review"),
    ("/api/musicbrainz/corrections/write", "POST", "library.files.edit_tags"),
    ("/api/musicbrainz/corrections/write", "GET", "library.problems.read"),
    ("/api/musicbrainz/corrections/write/{run_id}/dismiss", "POST", "library.files.edit_tags"),
    ("/api/musicbrainz/corrections/notice/dismiss", "POST", "library.metadata_matches.review"),
]
CORRECTION = {"field": "album_artist", "label": "Album artist", "disc_number": 0, "track_number": 0,
              "current_value": "Fixture Singer", "proposed_value": "Fixture Band", "kind": "album_artist_renamed",
              "mode": "review", "state": "pending", "source": "musicbrainz"}
ALBUM = {"album_key": "lumor", "album_title": "Lumor Ïvel", "artist_name": "Fixture Singer", "year": 1974,
         "cover_path": "covers/lumor.jpg", "track_count": 12, "file_types": ["FLAC"], "release_mbid": RELEASE, "queued_at": None,
         "corrections": [dict(CORRECTION)]}


class Corrections:
    def __init__(self, albums=(ALBUM,), *, fail=False, notice=None):
        self.albums = [dict(album) for album in albums]
        self.fail = fail
        self.notice = notice
        self.calls = []
        self.run = {"action": "undo", "checked": 0, "total": 4300, "running": True, "failed": False}
        self.going = False
        self.states_ready = True

    def matcher_notice(self):
        self.calls.append(("matcher_notice", {}))
        if self.fail:
            raise RuntimeError("database unavailable")
        return self.notice

    def dismiss_matcher_notice(self):
        self.calls.append(("dismiss_matcher_notice", {}))
        dismissed, self.notice = self.notice is not None, None
        return dismissed

    def list_correction_summaries(self, *, album_keys=None, offset=0, limit=None):
        self.calls.append(("list_correction_summaries", {"album_keys": album_keys, "offset": offset, "limit": limit}))
        if self.fail:
            raise RuntimeError("database unavailable")
        rows = [{**{key: value for key, value in album.items() if key not in {"corrections", "track_count", "file_types"}},
                 "correction_count": len(album["corrections"])} for album in self.albums
                if album_keys is None or album["album_key"] in album_keys]
        return {"items": rows[offset:None if limit is None else offset + limit], "total": len(self.albums)}

    def get_correction(self, *, album_key):
        self.calls.append(("get_correction", {"album_key": album_key}))
        if self.fail:
            raise RuntimeError("database unavailable")
        return next((album for album in self.albums if album["album_key"] == album_key), None)

    def edits_queue(self, *, section, collapsed=frozenset(), query=None):
        self.calls.append(("edits_queue", {"section": section, "collapsed": collapsed,
                                           **({} if query is None else {"query": query})}))
        kinds = [{"kind": "case", "albums": 1, "rows": 2, "private": "x"}, {"kind": "spacing", "albums": 3, "rows": 3}]
        return {"kinds": kinds, "write_count": 9,
                "settings": {"auto_submit_bulks": True, "next_run_at": NOW.isoformat(), "changed_by": 7},
                "pages": {group["kind"]: self._page(None, 2) for group in kinds if group["kind"] not in collapsed}}

    def queue_filter_counts(self):
        self.calls.append(("queue_filter_counts", {}))
        return {"ready": self.states_ready, "choices": choices(automatic=False), "counts": [
            {"state": "state_pending", "kind": "case", "rows": 4, "left_rows": 0, "private": "x"}] if self.states_ready else []}

    def edits_queue_flat_page(self, *, after, limit, through=None, wanted=None):
        self.calls.append(("edits_queue_flat_page", {"wanted": wanted}))
        return {"albums": [], "more": False, "next": None, "reached": True}

    def edits_queue_sections(self, *, collapsed=frozenset(), query=None, **filtered):
        self.calls.append(("edits_queue_sections", {"collapsed": collapsed, **({} if query is None else {"query": query}),
                                                    **filtered}))
        if filtered and not self.states_ready:
            return None
        kinds = [{"kind": "case", "albums": 1, "rows": 2}, {"kind": "spacing", "albums": 3, "rows": 3}]
        return {"sections": {section: {"kinds": kinds, "pages": {group["kind"]: self._page(None, 2) for group in kinds
                                                                  if group["kind"] not in collapsed}}
                             for section in ("review", "applied")},
                **({} if query is None else {"partial": query == "the"}),
                "write_count": 9, "settings": {"auto_submit_bulks": True, "next_run_at": NOW.isoformat(), "changed_by": 7}}

    def edits_queue_page(self, *, section, kind, after, limit, through=None, **filtered):
        self.calls.append(("edits_queue_page", {"section": section, "kind": kind, "after": after, "limit": limit,
                                                **({"through": through} if through else {}), **filtered}))
        page = self._page(after, limit)
        listed = [album["album_key"] for album in page["albums"]]
        return {**page, "reached": not page["more"] or through is None or through <= listed[-1]}

    @staticmethod
    def _page(after, limit):
        albums = [{**ALBUM, "album_key": f"album-{number}", "sort_title": "lumor ïvel", "track_count": 12,
                   "release_mbid": "00000000-0000-4000-8000-0000000000c2", "discogs_release_id": None,
                   "rows": [{**CORRECTION, "private": "x"}]} for number in range(3)]
        following = [album for album in albums if after is None or (album["sort_title"], album["album_key"]) > after]
        return {"albums": following[:limit], "more": len(following) > limit}

    def decide_rows(self, **kwargs):
        self.calls.append(("decide_rows", kwargs))
        if self.fail:
            raise RuntimeError("database unavailable")
        return 2

    def start_decision_run(self, **kwargs):
        self.calls.append(("start_decision_run", kwargs))
        return self.run if self.run and not self.going else None

    def decision_run(self):
        return self.run if self.going else None

    def clear_applied(self, **kwargs):
        self.calls.append(("clear_applied", kwargs))
        return 5

    def save_move_target(self, **target):
        self.calls.append(("save_move_target", target))
        if self.fail:
            raise RuntimeError("database unavailable")
        return target["album_key"] == "lumor" and target["local_track_id"] == 41

    def split_plan(self, *, album_key, part=0):
        self.calls.append(("split_plan", {"album_key": album_key, "part": part}))
        return {"file_name": "Harbor Lights.mp3", "parts": [{"name": "01 - Harbor Gate.mp3", "length_seconds": 185}]} \
            if album_key == "harbor" else None

    def conversion_plan(self, *, album_key):
        self.calls.append(("conversion_plan", {"album_key": album_key}))
        return {"formats": "WavPack", "format": "flac", "dsd": False,
                "files": [{"name": "01 - Tide.wv", "new_name": "01 - Tide.flac", "length_seconds": 185}]} \
            if album_key == "tide" else None

    def save_queue_settings(self, *, auto_submit_bulks, actor_account_id):
        self.calls.append(("save_queue_settings", {"auto_submit_bulks": auto_submit_bulks,
                                             "actor_account_id": actor_account_id}))
        return {"auto_submit_bulks": auto_submit_bulks, "next_run_at": NOW.isoformat() if auto_submit_bulks else None}


def owner():
    return actor_with("catalogue.enrichment.request", "library.problems.read", "library.metadata_matches.review")


def app(actor=None, corrections=None, lookups=None):
    built = app_for(actor or owner(), lookups or LookupService())
    built.state.musicbrainz_correction_service = corrections or Corrections()
    built.state.woken = []
    built.state.edits_queue_decision_runner = SimpleNamespace(wake=lambda: built.state.woken.append(1))
    return built


def test_routes_are_registered_with_the_musicbrainz_owner_capabilities():
    paths = collect_route_paths(app())
    for path, method, capability in ROUTES:
        assert path in paths
        assert private_action_for_route(method, path) == capability


@pytest.mark.parametrize("method,path,body", [
    ("GET", "/api/musicbrainz/corrections/albums", None),
    ("GET", "/api/musicbrainz/corrections?album_key=lumor", None),
    ("GET", "/api/musicbrainz/corrections/edits?section=applied", None),
    ("GET", "/api/musicbrainz/corrections/edits/case?section=applied", None),
    ("GET", "/api/musicbrainz/corrections/edits/filter", None),
    ("POST", "/api/musicbrainz/corrections/rows/undo", {"section": "applied", "all": True}),
    ("POST", "/api/musicbrainz/corrections/clear-applied", None),
    ("PUT", "/api/musicbrainz/corrections/settings", {"auto_submit_bulks": True}),
    ("POST", "/api/musicbrainz/corrections/write", {"all": True}),
    ("GET", "/api/musicbrainz/corrections/write", None),
    ("POST", "/api/musicbrainz/corrections/write/r1/dismiss", None),
    ("POST", "/api/musicbrainz/corrections/notice/dismiss", None),
    ("GET", "/api/musicbrainz/corrections/split-plan?album_key=harbor", None),
    ("GET", "/api/musicbrainz/corrections/convert-plan?album_key=tide", None),
    ("POST", "/api/musicbrainz/corrections/written-cue/undo", {"album_key": "harbor"}),
    ("GET", "/api/musicbrainz/corrections/history/undo?undo_ref=tags:12", None),
    ("POST", "/api/musicbrainz/corrections/history/undo", {"undo_ref": "tags:12"}),
    ("PUT", "/api/musicbrainz/corrections/move-target", {"album_key": "lumor", "local_track_id": 41,
                                                         "parent_path": "", "folder_name": "", "folder_name_custom": False}),
])
def test_a_member_who_is_not_the_library_owner_is_refused_and_nothing_runs(method, path, body):
    corrections, lookups = Corrections(), LookupService()
    member = actor_with("catalogue.enrichment.request", "library.problems.read", "library.metadata_matches.review",
                        owner=False)

    status, _payload = request(app(member, corrections, lookups), method, path, json_body=body)

    assert status == 403
    assert corrections.calls == [] and lookups.calls == []


PICKED = {"album_key": "lumor", "field": "album_artist", "disc_number": 0, "track_number": 0,
          "current_value": "Fixture Singer", "proposed_value": "Fixture Band"}


@pytest.mark.parametrize("action,body", [
    ("undo", {"section": "applied", "rows": [PICKED]}),
    ("undo", {"section": "review", "rows": [PICKED, {**PICKED, "field": "album"}]}),
    ("approve", {"section": "review", "rows": [PICKED]}),
    ("unapprove", {"section": "review", "rows": [PICKED]}),
    ("redo", {"section": "applied", "rows": [PICKED]}),
    # A change undone while it waited is redone where it stands.
    ("redo", {"section": "review", "rows": [PICKED]}),
    # A split approved from its dialog names the format the dialog showed; anything but text is no format.
    ("approve", {"section": "review", "rows": [PICKED], "split_format": "mp3"}),
    ("approve", {"section": "review", "rows": [PICKED], "split_format": 5}),
])
def test_row_decisions_name_the_picked_changes_and_the_actor_comes_from_the_session(action, body):
    corrections = Corrections()

    status, payload = request(app(corrections=corrections), "POST", f"/api/musicbrainz/corrections/rows/{action}",
                              json_body=body)

    assert (status, payload) == (200, {"decided": 2})
    chosen = body.get("split_format") if isinstance(body.get("split_format"), str) else None
    assert corrections.calls == [("decide_rows", {"action": action, "section": body["section"], "rows": body["rows"],
                                                  "actor_account_id": 7, "split_format": chosen})]


@pytest.mark.parametrize("action,field,woken", [
    ("approve", "release", [1]), ("redo", "release", [1]), ("undo", "release", []), ("approve", "album_artist", [])])
def test_an_approved_release_found_by_sound_wakes_the_look_ups_at_once(action, field, woken):
    built, told = app(corrections=Corrections()), []
    built.state.sound_lookup_worker = SimpleNamespace(wake=lambda: told.append(1))

    status, _payload = request(built, "POST", f"/api/musicbrainz/corrections/rows/{action}", json_body={
        "section": "applied" if action == "redo" else "review", "rows": [{**PICKED, "field": field}]})

    assert (status, told) == (200, woken)


@pytest.mark.parametrize("action,section", [("approve", "review"), ("unapprove", "review"), ("undo", "review"),
                                            ("undo", "applied"), ("undo", None), ("approve", None)])
def test_all_records_a_run_wakes_the_worker_and_answers_at_once(action, section):
    corrections = Corrections()
    built = app(mover(), corrections)  # One who may move files: the run passes nothing by for that.

    status, payload = request(built, "POST", f"/api/musicbrainz/corrections/rows/{action}",
                              json_body={"all": True, **({"section": section} if section else {})})

    assert (status, payload) == (202, {"run": corrections.run})
    assert corrections.calls == [("start_decision_run", {"action": action, "section": section, "actor_account_id": 7})]
    assert built.state.woken == [1]


SEEN = json.dumps([31, NOW.isoformat()])


def test_a_page_read_after_the_queue_marks_what_came_since(monkeypatch):
    corrections = Corrections()
    page = corrections._page(None, 1)
    page["albums"][0]["rows"][0]["late"] = True
    corrections.edits_queue_page = lambda **asked: corrections.calls.append(asked) or page

    status, body = request(app(corrections=corrections), "GET",
                           f"/api/musicbrainz/corrections/edits/case?section=review&seen={quote(SEEN)}")

    assert status == 200 and corrections.calls[0]["seen"] == (31, NOW)
    assert body["albums"][0]["rows"][0]["late"] is True
    assert request(app(corrections=corrections), "GET",
                   "/api/musicbrainz/corrections/edits/case?section=review&seen=later")[0] == 400


# What the page itself puts on a row it draws: its place in the list, its joined members and words, what its
# "Move to" box holds, and that it is being saved now. Everything else it reads of a row is the server's.
_PAGE_MADE_ROW_FIELDS = {"id", "section", "members", "changes", "save_id", "fieldLabel", "tracksLabel", "move_typed", "move_error",
                         "saving", "edition_change", "placed_by", "shown_unknown"}


def test_every_row_field_the_queues_page_reads_is_in_the_routes_answer():
    """A field the page reads and the route leaves out shows nothing in the app, while the page's own tests, which
    write their rows themselves, pass."""
    from pathlib import Path

    page_code = (Path(__file__).resolve().parents[2] / "music_app/static/js/runtime/musicbrainz-corrections.js").read_text("utf-8")
    queue_code = page_code[page_code.index("const editsQueueRowId = "):]
    read = set(re.findall(r"\b(?:row|member)\??\.([a-z_A-Z]+)\b(?!\()", queue_code)) - _PAGE_MADE_ROW_FIELDS - {"parentElement"}
    corrections = Corrections()
    page = corrections._page(None, 1)
    album = page["albums"][0]
    first = album["rows"][0]
    # A row that has every field; the page takes the album's own facts from the album.
    album["rows"] = [{**{field: "x" for field in read}, **first}]
    album.setdefault("folder_name", "x")
    corrections.edits_queue_page = lambda **asked: page

    _status, body = request(app(corrections=corrections), "GET", "/api/musicbrainz/corrections/edits/case?section=applied")

    [answered] = body["albums"]
    missing = read - set(answered["rows"][0]) - set(answered)
    assert {"kind", "state", "reason", "artists_joined", "move_home"} <= read
    assert not missing, f"read by the page, not sent by the route: {sorted(missing)}"


def test_a_page_says_which_rows_are_one_change_of_the_artist_and_album_artist():
    """Without the mark the page shows the album artist and its tracks' artists as rows of their own."""
    corrections = Corrections()
    page = corrections._page(None, 1)
    first = page["albums"][0]["rows"][0]
    page["albums"][0]["rows"] = [{**first, "artists_joined": True}, {**first, "artists_joined": False}]
    corrections.edits_queue_page = lambda **asked: page

    _status, body = request(app(corrections=corrections), "GET", "/api/musicbrainz/corrections/edits/case?section=applied")

    joined, alone = body["albums"][0]["rows"]
    assert joined["artists_joined"] is True and "artists_joined" not in alone


def test_the_unread_rests_of_a_selection_are_decided_by_a_run_from_the_place_each_page_ended():
    corrections = Corrections()
    built = app(corrections=corrections)

    status, payload = request(built, "POST", "/api/musicbrainz/corrections/rows/undo", json_body={
        "rests": [{"section": "review", "kind": "case", "after": '["a title", "album 1"]', "before": 2, "changes": 84998},
                  {"section": "applied", "kind": "spacing", "after": None, "before": 0, "changes": 4}], "seen": SEEN})

    assert (status, payload) == (202, {"run": corrections.run})
    assert corrections.calls == [("start_decision_run", {"action": "undo", "section": None, "actor_account_id": 7,
                                                         "seen": (31, NOW), "rests": [
        {"section": "review", "kind": "case", "after": ("a title", "album 1"), "before": 2, "changes": 84998},
        {"section": "applied", "kind": "spacing", "after": None, "before": 0, "changes": 4}]})]
    assert built.state.woken == [1]


REST = {"section": "review", "kind": "case", "after": None, "before": 0, "changes": 1}


@pytest.mark.parametrize("action,body", [
    ("undo", {"rests": [], "seen": SEEN}),
    ("undo", {"rests": [REST]}),
    ("undo", {"rests": [REST], "seen": ""}),
    ("undo", {"rests": [REST], "seen": '[31, "2026-12-27T10:00:00"]'}),
    ("undo", {"rests": [REST], "seen": '[-1, "2026-12-27T10:00:00+00:00"]'}),
    ("undo", {"rests": [REST], "seen": '["31", 5]'}),
    ("undo", {"rests": [{**REST, "changes": True}], "seen": SEEN}),
    ("undo", {"rests": [{**REST, "before": -1}], "seen": SEEN}),
    ("redo", {"rests": [{**REST, "section": "needed"}], "seen": SEEN}),
    ("undo", {"rests": [REST], "seen": SEEN, "all": True}),
    ("undo", {"rests": [REST] * 101, "seen": SEEN}),
    ("undo", {"rests": [REST, REST], "seen": SEEN}),
    ("undo", {"rests": [{**REST, "after": "not a place"}], "seen": SEEN}),
    ("undo", {"rests": [{**REST, "kind": "a\x00"}], "seen": SEEN}),
    ("undo", {"rests": [{**REST, "section": "needed"}], "seen": SEEN}),
    ("undo", {"rests": [{"section": "review", "kind": "case"}], "seen": SEEN}),
    ("approve", {"rests": [{**REST, "section": "applied"}], "seen": SEEN}),
])
def test_a_rest_names_a_section_its_action_is_for_a_kind_and_a_place(action, body):
    corrections = Corrections()

    assert request(app(corrections=corrections), "POST", f"/api/musicbrainz/corrections/rows/{action}",
                   json_body=body)[0] == 400
    assert corrections.calls == []


def test_one_run_goes_at_a_time_and_nothing_to_decide_starts_none():
    corrections = Corrections()
    corrections.going = True
    built = app(corrections=corrections)

    assert request(built, "POST", "/api/musicbrainz/corrections/rows/undo", json_body={"all": True}) == (
        409, {"detail": "The changes are already being approved or undone."})
    assert request(built, "GET", "/api/musicbrainz/corrections/rows/run") == (200, {"run": corrections.run})
    corrections.run, corrections.going = None, False
    assert request(built, "POST", "/api/musicbrainz/corrections/rows/undo", json_body={"all": True}) == (
        200, {"run": None})
    assert built.state.woken == []


def test_a_server_without_the_worker_records_no_run():
    corrections = Corrections()
    built = app(corrections=corrections)
    built.state.edits_queue_decision_runner = None

    assert request(built, "POST", "/api/musicbrainz/corrections/rows/undo", json_body={"all": True})[0] == 503
    assert corrections.calls == []


@pytest.mark.parametrize("action,body", [
    ("undo", {}),
    ("undo", {"section": "applied"}),
    ("undo", {"section": "applied", "rows": []}),
    ("undo", {"section": "applied", "rows": [PICKED] * 501}),
    ("undo", {"section": "applied", "all": False}),
    ("undo", {"section": "applied", "all": True, "rows": [PICKED]}),
    ("undo", {"section": ["applied"], "all": True}),
    ("undo", {"section": "kept", "all": True}),
    ("undo", {"section": "applied", "rows": [{**PICKED, "album_key": 5}]}),
    ("undo", {"section": "applied", "rows": [{**PICKED, "album_key": " "}]}),
    ("undo", {"section": "applied", "rows": [{**PICKED, "disc_number": "1"}]}),
    ("undo", {"section": "applied", "rows": [{**PICKED, "track_number": True}]}),
    ("undo", {"section": "applied", "rows": [{**PICKED, "current_value": "a\x00"}]}),
    ("undo", {"section": "applied", "rows": [{**PICKED, "kind": "case"}]}),
    ("undo", {"section": "applied", "rows": [{key: value for key, value in PICKED.items() if key != "field"}]}),
    ("approve", {"section": "applied", "all": True}),
    ("unapprove", {"section": "applied", "rows": [PICKED]}),
    ("redo", {"section": "applied", "all": True}),
    ("redo", {"all": True}),
    ("skip", {"section": "review", "all": True}),
    ("delete", {"section": "review", "rows": [PICKED]}),
])
def test_row_decisions_reject_anything_but_picked_changes_or_all_of_a_known_section_and_action(action, body):
    corrections = Corrections()

    assert request(app(corrections=corrections), "POST", f"/api/musicbrainz/corrections/rows/{action}",
                   json_body=body)[0] == 400
    assert corrections.calls == []


def test_the_edits_queue_lists_kinds_and_pages_albums_without_private_fields():
    corrections = Corrections()

    status, kinds = request(app(corrections=corrections), "GET", "/api/musicbrainz/corrections/edits?section=review")
    after = quote(json.dumps(["lumor ïvel", "album-0"]))
    _status, page = request(app(corrections=corrections), "GET",
                            f"/api/musicbrainz/corrections/edits/case?section=applied&after={after}&limit=1")

    assert status == 200
    assert kinds["kinds"] == [{"kind": "case", "albums": 1, "rows": 2}, {"kind": "spacing", "albums": 3, "rows": 3}]
    assert kinds["write_count"] == 9
    assert kinds["settings"] == {"auto_submit_bulks": True, "next_run_at": NOW.isoformat()}
    assert [album["album_key"] for album in page["albums"]] == ["album-1"]
    assert json.loads(page["next_after"]) == ["lumor ïvel", "album-1"]
    assert page["albums"][0]["sort_title"] == "lumor ïvel", "a redone change is placed by it"
    # The Source column links the release; "all 12 tracks" needs the album's track count.
    assert {field: page["albums"][0][field] for field in ("release_mbid", "discogs_release_id", "track_count")} == {
        "release_mbid": "00000000-0000-4000-8000-0000000000c2", "discogs_release_id": None, "track_count": 12}
    for bad in ("nonsense", '["only one"]', '[1, 2]', '["a", "\\u0000"]'):
        assert request(app(), "GET", f"/api/musicbrainz/corrections/edits/case?after={quote(bad)}")[0] == 400
    assert "private" not in page["albums"][0]["rows"][0] and "track_title" in page["albums"][0]["rows"][0]
    assert request(app(), "GET", "/api/musicbrainz/corrections/edits?section=every")[0] == 400


def test_a_page_read_through_an_album_says_whether_it_reached_it_and_a_plain_page_says_nothing():
    corrections = Corrections()

    _status, short = request(app(corrections=corrections), "GET",
                             "/api/musicbrainz/corrections/edits/case?section=review&limit=1&through=album-2")
    _status, holding = request(app(corrections=corrections), "GET",
                               "/api/musicbrainz/corrections/edits/case?section=review&limit=2&through=album-1")
    _status, plain = request(app(corrections=corrections), "GET",
                             "/api/musicbrainz/corrections/edits/case?section=review&limit=1")

    assert corrections.calls[0] == ("edits_queue_page", {"section": "review", "kind": "case", "after": None, "limit": 1,
                                                         "through": "album-2"})
    assert [album["album_key"] for album in short["albums"]] == ["album-0"] and short["reached"] is False
    assert holding["reached"] is True
    assert "reached" not in plain and "through" not in corrections.calls[2][1]
    for bad in ("x" * 1025, "a\x00b", " "):
        assert request(app(), "GET", f"/api/musicbrainz/corrections/edits/case?through={quote(bad)}")[0] == 400


def test_one_read_opens_the_edits_queue_with_each_open_kinds_first_page_and_a_collapsed_kind_waits():
    corrections = Corrections()

    _status, queue = request(app(corrections=corrections), "GET",
                             "/api/musicbrainz/corrections/edits?section=applied&collapsed=spacing")

    assert corrections.calls == [("edits_queue", {"section": "applied", "collapsed": frozenset({"spacing"})})]
    assert list(queue["pages"]) == ["case"], "a collapsed kind's page is read when it is opened"
    page = queue["pages"]["case"]
    assert [album["album_key"] for album in page["albums"]] == ["album-0", "album-1"]
    assert json.loads(page["next_after"]) == ["lumor ïvel", "album-1"]
    assert "private" not in page["albums"][0]["rows"][0]
    _status, every = request(app(corrections=Corrections()), "GET", "/api/musicbrainz/corrections/edits?section=applied")
    assert list(every["pages"]) == ["case", "spacing"]
    assert request(app(), "GET", f"/api/musicbrainz/corrections/edits?collapsed={'x' * 1025}")[0] == 400


def test_the_one_page_edits_queue_reads_both_sections_in_one_read_with_settings_and_the_write_count_once():
    corrections = Corrections()

    status, queue = request(app(corrections=corrections), "GET",
                            "/api/musicbrainz/corrections/edits?section=all&collapsed=spacing")

    assert status == 200
    assert corrections.calls == [("edits_queue_sections", {"collapsed": frozenset({"spacing"})})]
    assert queue["section"] == "all" and list(queue["sections"]) == ["review", "applied"]
    for section in ("review", "applied"):
        assert queue["sections"][section]["kinds"] == [{"kind": "case", "albums": 1, "rows": 2},
                                                       {"kind": "spacing", "albums": 3, "rows": 3}]
        assert list(queue["sections"][section]["pages"]) == ["case"]
        assert "private" not in queue["sections"][section]["pages"]["case"]["albums"][0]["rows"][0]
    assert queue["write_count"] == 9
    assert queue["settings"] == {"auto_submit_bulks": True, "next_run_at": NOW.isoformat()}
    assert "writes_enabled" in queue and "write_run" in queue


def test_the_search_box_query_reaches_the_queues_reads_and_an_empty_box_asks_for_the_whole_queue():
    corrections = Corrections()

    status, found = request(app(corrections=corrections), "GET",
                            "/api/musicbrainz/corrections/edits?section=all&query=Harbor%20bells")
    _status, many = request(app(corrections=corrections), "GET", "/api/musicbrainz/corrections/edits?section=all&query=the")
    _status, one = request(app(corrections=corrections), "GET", "/api/musicbrainz/corrections/edits?section=review&query=the")
    _status, whole = request(app(corrections=corrections), "GET", "/api/musicbrainz/corrections/edits?section=all&query=%20")

    assert status == 200 and found["partial"] is False and many["partial"] is True
    assert corrections.calls[0] == ("edits_queue_sections", {"collapsed": frozenset(), "query": "Harbor bells"})
    assert corrections.calls[2] == ("edits_queue", {"section": "review", "collapsed": frozenset(), "query": "the"})
    assert "private" not in found["sections"]["review"]["pages"]["case"]["albums"][0]["rows"][0]
    assert one["kinds"] and "sections" not in one
    # An empty box is the whole queue: no search is asked, and nothing says how much a search found.
    assert corrections.calls[3] == ("edits_queue_sections", {"collapsed": frozenset()}) and "partial" not in whole


FILTERED = queue_filter(["state_pending", "state_approved"], ["state_approved"], ["case"])
FILTER_QUERY = "states=state_approved,state_pending&left=state_approved&kinds=case"


def test_the_filter_reaches_the_queues_reads_and_its_runs_and_nothing_else_does():
    corrections = Corrections()
    built = app(corrections=corrections)
    root = "/api/musicbrainz/corrections"
    named = {"filter": {"states": ["state_pending", "state_approved"], "left": ["state_approved"], "kinds": ["case"]}}

    assert request(built, "GET", f"{root}/edits?section=all&{FILTER_QUERY}")[0] == 200
    assert request(built, "GET", f"{root}/edits/case?section=review&{FILTER_QUERY}")[0] == 200
    assert request(built, "GET", f"{root}/flat?{FILTER_QUERY}")[0] == 200
    assert request(built, "POST", f"{root}/rows/approve", json_body={"all": True, **named})[0] == 202
    assert [call[1].get("wanted") for call in corrections.calls] == [FILTERED] * 4

    corrections.calls.clear()
    assert request(built, "GET", f"{root}/edits?section=all&states=&left=&kinds=")[0] == 200
    assert "wanted" not in corrections.calls[0][1], "an empty filter is none"


def test_the_filters_counts_come_with_its_choices_and_none_until_they_are_complete():
    corrections = Corrections()
    built = app(corrections=corrections)

    status, told = request(built, "GET", "/api/musicbrainz/corrections/edits/filter")
    assert status == 200 and told["ready"] is True
    assert told["counts"] == [{"state": "state_pending", "kind": "case", "rows": 4, "left_rows": 0}]
    assert [choice["key"] for choice in told["choices"]] == ["pending", "to_write", "applied", "written", "undone", "failed"]
    assert corrections.calls == [("queue_filter_counts", {})]

    corrections.states_ready = False
    told = request(built, "GET", "/api/musicbrainz/corrections/edits/filter")[1]
    assert told["ready"] is False and told["counts"] == []
    status, refused = request(built, "GET", f"/api/musicbrainz/corrections/edits?section=all&{FILTER_QUERY}")
    assert status == 409 and "still being counted" in str(refused)
    assert request(built, "GET", "/api/musicbrainz/corrections/edits?section=all")[0] == 200


@pytest.mark.parametrize("path", [
    "edits?section=all&states=pending", "edits?section=all&left=state_pending", "edits?section=applied&kinds=case",
    "edits?section=all&kinds=" + "x" * 101, "edits/case?states=state_unknown", "flat?states=state_pending&left=state_applied",
])
def test_a_filter_the_menu_cannot_send_is_refused_and_nothing_is_read(path):
    corrections = Corrections()

    assert request(app(corrections=corrections), "GET", f"/api/musicbrainz/corrections/{path}")[0] == 400
    assert corrections.calls == []


@pytest.mark.parametrize("path", [
    f"/api/musicbrainz/corrections/edits?section=all&query={'x' * 201}",
    f"/api/musicbrainz/corrections/edits?section=all&query={'%20'.join(f'word{number}' for number in range(9))}",
    "/api/musicbrainz/corrections/edits?section=all&query=a%00b",
    # No word long enough for the index: such a search would read every change.
    "/api/musicbrainz/corrections/edits?section=all&query=k9%20a",
    f"/api/musicbrainz/corrections/edits?section=review&query={'x' * 201}",
])
def test_a_query_the_search_box_cannot_send_is_refused_and_nothing_is_read(path):
    corrections = Corrections()

    assert request(app(corrections=corrections), "GET", path)[0] == 400
    assert corrections.calls == []


@pytest.mark.parametrize("body", [{}, {"auto_submit_bulks": "true"}, {"auto_submit_bulks": 1},
                                  {"auto_submit_bulks": True, "next_run_at": "now"}])
def test_auto_submit_bulks_takes_exactly_one_boolean(body):
    corrections = Corrections()

    status, _payload = request(app(corrections=corrections), "PUT", "/api/musicbrainz/corrections/settings",
                               json_body=body)

    assert status == 400 and corrections.calls == []


def test_auto_submit_bulks_is_saved_by_the_session_actor():
    corrections = Corrections()

    status, payload = request(app(corrections=corrections), "PUT", "/api/musicbrainz/corrections/settings",
                              json_body={"auto_submit_bulks": True})

    assert (status, payload["settings"]["auto_submit_bulks"]) == (200, True)
    assert corrections.calls == [("save_queue_settings", {"auto_submit_bulks": True, "actor_account_id": 7})]


def test_a_failing_store_is_unavailable_not_an_error_page():
    status, payload = request(app(corrections=Corrections(fail=True)), "POST",
                              "/api/musicbrainz/corrections/rows/undo",
                              json_body={"section": "applied", "rows": [PICKED]})

    assert status == 503 and payload["detail"] == "MusicBrainz corrections are unavailable."


def test_the_drawers_read_brings_a_reviewer_the_matchers_notification_and_its_delete_dismisses_it():
    corrections = Corrections(notice={"raised_at": NOW, "albums": 37})
    built = app(corrections=corrections)

    status, payload = request(built, "GET", "/api/musicbrainz/lookups")
    assert status == 200 and payload["matcher_notice"] == {"raised_at": NOW.isoformat(), "albums": 37}

    assert request(built, "POST", "/api/musicbrainz/corrections/notice/dismiss") == (200, {"dismissed": True})
    assert request(built, "GET", "/api/musicbrainz/lookups")[1]["matcher_notice"] is None
    assert request(built, "POST", "/api/musicbrainz/corrections/notice/dismiss") == (200, {"dismissed": False})


def test_someone_who_cannot_review_corrections_gets_no_notification_and_nothing_is_read():
    corrections = Corrections(notice={"raised_at": NOW, "albums": 37})
    reader = actor_with("catalogue.enrichment.request", "library.problems.read")

    status, payload = request(app(reader, corrections), "GET", "/api/musicbrainz/lookups")

    assert status == 200 and payload["matcher_notice"] is None
    assert corrections.calls == []
    assert request(app(reader, corrections), "POST", "/api/musicbrainz/corrections/notice/dismiss")[0] == 403


def test_an_unreadable_notification_leaves_the_drawers_other_cards():
    status, payload = request(app(corrections=Corrections(fail=True)), "GET", "/api/musicbrainz/lookups")

    assert status == 200 and payload["matcher_notice"] is None and "batches" in payload


def _pf_request(corrections, *, owner=True):
    actor = SimpleNamespace(account_id=3, current_library_id=1,
                            library_relationships=(SimpleNamespace(library_id=1, is_primary_owner=owner),))
    return SimpleNamespace(state=SimpleNamespace(current_actor=actor), app=SimpleNamespace(state=SimpleNamespace(
        musicbrainz_correction_service=corrections, config={}, logger=logging.getLogger("test"))))


def test_one_album_correction_returns_its_stored_rows():
    corrections = Corrections()

    status, payload = request(app(corrections=corrections), "GET", "/api/musicbrainz/corrections?album_key=lumor")

    assert status == 200
    assert payload["correction"] == {"album_key": "lumor", "correction_count": 1, "corrections": [CORRECTION]}
    assert corrections.calls == [("get_correction", {"album_key": "lumor"})]
    assert request(app(corrections=corrections), "GET", "/api/musicbrainz/corrections?album_key=none")[0] == 404


SAMPLE = {**ALBUM, "album_key": "sample", "album_title": "The Sample", "artist_name": "The Example Project"}


def _page():
    return {"items": [{"key": "lumor::year::1974", "name": "Lumor Ïvel", "problem_reasons": ["Missing year"],
                       "detail_loaded": False},
                      {"key": "musicbrainz-artist:7", "entity_kind": "artist", "name": "Axxis"}], "count": 2,
            "initial_detail": {"key": "lumor::year::1974", "problem_reasons": ["Missing year"]}}


def test_listed_albums_gain_the_label_from_stored_counts_only():
    corrections = Corrections([ALBUM, SAMPLE])
    payload = _page()

    project_correction_problems_into_problematic_files(_pf_request(corrections), payload)

    assert corrections.calls == [("list_correction_summaries", {"album_keys": ["lumor", "lumor"], "offset": 0,
                                                                 "limit": None})]
    listed = payload["items"][0]
    assert listed["problem_reasons"] == ["Missing year", "Data Correction Needed"]
    assert listed["musicbrainz_correction"] == {"album_key": "lumor", "correction_count": 1}
    assert payload["initial_detail"]["problem_reasons"] == ["Missing year", "Data Correction Needed"]
    assert payload["musicbrainz_correction_album_count"] == 2


def test_correction_only_albums_never_enlarge_the_complete_list():
    without = _page()
    project_correction_problems_into_problematic_files(_pf_request(Corrections([])), without)
    many = [{**ALBUM, "album_key": f"album-{number}", "album_title": f"Album {number}"} for number in range(5000)]
    payload = _page()

    project_correction_problems_into_problematic_files(_pf_request(Corrections([ALBUM, *many])), payload)

    assert len(payload["items"]) == len(without["items"]) == payload["count"] == 2
    # Only the label, its count and the total grow the response, by a fixed amount.
    growth = len(json.dumps(payload)) - len(json.dumps(without))
    assert 0 < growth < 400


def test_correction_only_albums_come_in_pages():
    corrections = Corrections([ALBUM, SAMPLE])

    status, first = request(app(corrections=corrections), "GET", "/api/musicbrainz/corrections/albums?offset=0&limit=1")
    _status, second = request(app(corrections=corrections), "GET", "/api/musicbrainz/corrections/albums?offset=1&limit=1")

    assert status == 200
    assert [item["key"] for item in first["items"]] == ["musicbrainz-correction:lumor"]
    assert (first["total"], first["next_offset"], second["next_offset"]) == (2, 1, None)
    row = second["items"][0]
    # The response names the cover by an opaque reference, never by its path.
    assert "cover_path" not in row and row.pop("cover_ref")
    assert row == {
        "key": "musicbrainz-correction:sample", "entity_kind": "musicbrainz_correction", "name": "The Sample",
        "album_artist": "The Example Project", "year": 1974,
        "problem_reasons": ["Data Correction Needed"],
        "musicbrainz_correction": {"album_key": "sample", "correction_count": 1},
        "detail_loaded": False,
    }


def test_the_next_correction_page_is_read_after_the_previous_pages_last_album():
    class Paged(Corrections):
        def list_correction_summaries(self, *, after=None, **page):
            found = super().list_correction_summaries(**page)
            self.calls[-1][1]["after"] = after
            return {**found, "last": ("lumor", "lumor")}

    corrections = Paged([ALBUM, SAMPLE])
    path = "/api/musicbrainz/corrections/albums?offset={}&limit=1"
    _status, first = request(app(corrections=corrections), "GET", path.format(0))
    _status, second = request(app(corrections=corrections), "GET", path.format(1) + "&after=" + quote(first["next_after"]))

    assert json.loads(first["next_after"]) == ["lumor", "lumor"] and "next_after" not in second
    assert [call[1]["after"] for call in corrections.calls] == [None, ("lumor", "lumor")]


def test_a_correction_page_after_the_first_names_no_total_and_goes_on_while_the_list_does():
    class Later(Corrections):
        def list_correction_summaries(self, *, after=None, **page):
            found = super().list_correction_summaries(**page)
            # As the list answers a page read by key: no total, and whether an album follows the page.
            return {"items": found["items"], "more": after == ("lumor", "lumor"), "last": ("sample", "sample")}

    path = "/api/musicbrainz/corrections/albums?offset=1&limit=1&after={}"
    _status, goes_on = request(app(corrections=Later([ALBUM, SAMPLE])), "GET",
                               path.format(quote(json.dumps(["lumor", "lumor"]))))
    _status, ends = request(app(corrections=Later([ALBUM, SAMPLE])), "GET",
                            path.format(quote(json.dumps(["nadir", "nadir"]))))

    assert "total" not in goes_on and "total" not in ends
    assert goes_on["next_offset"] == 2 and json.loads(goes_on["next_after"]) == ["sample", "sample"]
    assert ends["next_offset"] is None and "next_after" not in ends


def test_a_searched_correction_page_names_its_text_and_ends_where_the_search_does():
    class Searched(Corrections):
        def list_correction_summaries(self, *, holding="", **page):
            found = super().list_correction_summaries(**page)
            self.calls[-1][1]["holding"] = holding
            # The total stays every album needing one: only ``more`` says whether the search goes on.
            return {**found, "total": 3748, "more": holding == "the", "last": ("lumor", "lumor")}

    corrections = Searched([ALBUM, SAMPLE])
    path = "/api/musicbrainz/corrections/albums?limit=1&query={}"
    _status, ended = request(app(corrections=corrections), "GET", path.format(quote(" Lumor ")))
    _status, more = request(app(corrections=corrections), "GET", path.format("the"))

    assert [call[1]["holding"] for call in corrections.calls] == ["Lumor", "the"]
    assert ended["next_offset"] is None and "next_after" not in ended
    assert more["next_offset"] == 1 and json.loads(more["next_after"]) == ["lumor", "lumor"]


@pytest.mark.parametrize("query", ["offset=-1", "limit=0", "limit=201", "after=x", "query=" + "x" * 201, "query=a%00b"])
def test_pages_are_bounded(query):
    assert request(app(), "GET", f"/api/musicbrainz/corrections/albums?{query}")[0] == 400


def test_a_loaded_detail_keeps_its_label_and_correction():
    corrections = Corrections()
    detail = {"key": "lumor", "problem_reasons": ["Missing year"]}

    project_correction_into_problematic_detail(_pf_request(corrections), detail)

    assert detail["problem_reasons"] == ["Missing year", "Data Correction Needed"]
    assert detail["musicbrainz_correction"]["corrections"] == [CORRECTION]
    assert corrections.calls == [("get_correction", {"album_key": "lumor"})]


def test_a_loaded_detail_whose_only_correction_was_undone_keeps_its_label_and_rows():
    undone = {**CORRECTION, "field": "title", "kind": "case", "mode": "auto", "state": "undone"}
    detail = {"key": "lumor", "problem_reasons": ["Missing year"]}

    project_correction_into_problematic_detail(_pf_request(Corrections([{**ALBUM, "corrections": [undone]}])), detail)

    assert detail["problem_reasons"] == ["Missing year", "Data Correction Needed"]
    assert [row["state"] for row in detail["musicbrainz_correction"]["corrections"]] == ["undone"]


def test_a_loaded_detail_with_only_automatic_changes_gets_no_label():
    automatic = {**CORRECTION, "field": "title", "kind": "case", "mode": "auto", "state": "applied"}
    corrections = Corrections([{**ALBUM, "corrections": [automatic]}])
    detail = {"key": "lumor", "problem_reasons": ["Missing year"]}

    project_correction_into_problematic_detail(_pf_request(corrections), detail)

    assert detail == {"key": "lumor", "problem_reasons": ["Missing year"]}


def test_non_owners_and_failures_leave_problematic_files_unchanged():
    payload = {"items": [{"key": "a", "name": "A"}], "count": 1}

    for request_ in (_pf_request(Corrections(), owner=False), _pf_request(Corrections(fail=True))):
        project_correction_problems_into_problematic_files(request_, payload)
        assert payload == {"items": [{"key": "a", "name": "A"}], "count": 1}


def mover():
    # Moving files takes the Owner role itself (a Move grant without it moves nothing) and, on the web, the
    # administrator capability besides (capability presets).
    return actor_with(*capability_keys_for_roles(["owner"]), "library.problems.read",
                      "library.metadata_matches.review", "library.files.move", "capability.admin")


@pytest.fixture()
def library_root(tmp_path):
    (tmp_path / "Library" / "Soundtracks").mkdir(parents=True)
    return tmp_path / "Library"


def test_a_found_tracks_folder_is_saved_resolved_inside_the_library(library_root, monkeypatch):
    monkeypatch.setattr("music_app.services.library_roots.get_library_roots",
                        lambda _config: [{"id": "main", "path": str(library_root)}])
    corrections = Corrections()
    body = {"album_key": "lumor", "local_track_id": 41, "parent_path": str(library_root / "Soundtracks"),
            "folder_name": "2019 - Various Artists - Northern Tales", "folder_name_custom": False}

    status, payload = request(app(mover(), corrections), "PUT", "/api/musicbrainz/corrections/move-target",
                              json_body=body)

    assert status == 200 and payload == {"saved": True, "folder_name": "2019 - Various Artists - Northern Tales"}
    assert corrections.calls == [("save_move_target", {**body, "actor_account_id": 7})]

    # A typed name is made safe for the file system, with no refusal.
    corrections.calls.clear()
    status, payload = request(app(mover(), corrections), "PUT", "/api/musicbrainz/corrections/move-target",
                              json_body={**body, "folder_name": "Harbor/Lights: Field?", "folder_name_custom": True})
    assert (status, payload["folder_name"]) == (200, "Harbor Lights Field")
    assert corrections.calls[0][1]["folder_name"] == "Harbor Lights Field"


@pytest.mark.parametrize("parent,name,reason", [
    ("Elsewhere", "Name", "Choose a folder inside your library"),
    ("Soundtracks/Missing", "Name", "That folder doesn't exist"),
    ("Soundtracks", "", "Invalid data correction request."),
])
def test_a_folder_outside_the_library_missing_or_unnamed_is_refused_with_why_and_not_saved(
        library_root, monkeypatch, parent, name, reason):
    monkeypatch.setattr("music_app.services.library_roots.get_library_roots",
                        lambda _config: [{"id": "main", "path": str(library_root)}])
    corrections = Corrections()
    named = str(library_root.parent / parent) if parent == "Elsewhere" else str(library_root / parent)
    (library_root.parent / "Elsewhere").mkdir(exist_ok=True)

    status, payload = request(app(mover(), corrections), "PUT", "/api/musicbrainz/corrections/move-target",
                              json_body={"album_key": "lumor", "local_track_id": 41, "parent_path": named,
                                         "folder_name": name, "folder_name_custom": True})

    assert status == 400 and payload["detail"] == reason
    assert corrections.calls == []


def test_an_empty_folder_clears_the_saved_one_and_a_track_with_no_folder_row_is_not_found(library_root, monkeypatch):
    monkeypatch.setattr("music_app.services.library_roots.get_library_roots",
                        lambda _config: [{"id": "main", "path": str(library_root)}])
    corrections = Corrections()
    cleared = {"album_key": "lumor", "local_track_id": 41, "parent_path": "", "folder_name": "",
               "folder_name_custom": False}
    assert request(app(mover(), corrections), "PUT", "/api/musicbrainz/corrections/move-target",
                   json_body=cleared) == (200, {"saved": True, "folder_name": ""})
    status, _payload = request(app(mover(), corrections), "PUT", "/api/musicbrainz/corrections/move-target",
                               json_body={**cleared, "local_track_id": 42})
    assert status == 404


def test_saving_a_folder_needs_the_move_capability(library_root):
    corrections = Corrections()
    status, _payload = request(app(owner(), corrections), "PUT", "/api/musicbrainz/corrections/move-target",
                               json_body={"album_key": "lumor", "local_track_id": 41, "parent_path": "",
                                          "folder_name": "", "folder_name_custom": False})
    assert status == 403 and corrections.calls == []


def test_a_found_tracks_folder_row_carries_its_track_and_saved_folder_and_its_album_the_proposed_folder_name():
    folder_row = {"field": "folder", "label": "Folder", "disc_number": 1, "track_number": 7, "current_value": "shared",
                  "proposed_value": "1:7", "kind": "release_folder", "mode": "review", "state": "pending",
                  "source": "musicbrainz", "track_title": "Lantern Song", "local_track_id": 41,
                  "move_parent": "X:\\Library\\Soundtracks", "move_folder": "2019 - Various Artists - Northern Tales",
                  "move_folder_custom": False, "move_home": "X:\\Library\\Northern Tales", "private": "x"}

    class Found(Corrections):
        @staticmethod
        def _page(after, limit):
            return {"albums": [{**ALBUM, "sort_title": "northern tales", "track_count": 1, "discogs_release_id": None,
                                "folder_name": "2019 - Various Artists - Northern Tales", "rows": [folder_row]}],
                    "more": False}

    status, payload = request(app(corrections=Found()), "GET",
                              "/api/musicbrainz/corrections/edits/release_folder?section=review")

    assert status == 200
    album = payload["albums"][0]
    assert album["folder_name"] == "2019 - Various Artists - Northern Tales"
    assert album["rows"] == [{key: value for key, value in folder_row.items() if key != "private"}]


def test_only_a_finished_split_or_conversion_says_what_it_made_and_what_became_of_its_old_file():
    finished = {"field": "convert", "label": "Files", "disc_number": 0, "track_number": 0, "current_value": "APE",
                "proposed_value": "1", "kind": "files_convert", "state": "finished", "made": "flac",
                "old_file": "“Low Tide.ape” was moved to the Recycle Bin."}

    class Finished(Corrections):
        @staticmethod
        def _page(after, limit):
            return {"albums": [{**ALBUM, "sort_title": "tide", "rows": [
                finished, {**finished, "state": "pending", "made": None, "old_file": None}]}], "more": False}

    _status, payload = request(app(corrections=Finished()), "GET",
                               "/api/musicbrainz/corrections/edits/files_convert?section=applied")
    first, second = payload["albums"][0]["rows"]
    assert (first["made"], first["old_file"]) == ("flac", finished["old_file"])
    assert not {"made", "old_file"} & set(second)


def test_saving_a_found_tracks_folder_resolves_only_the_named_folder_at_production_album_count(tmp_path, monkeypatch):
    # One realpath of the named folder and of each root, one isdir: never a listing, whatever the library holds.
    from tests.py.bounded_interactions import OperationCounts, _checked_in_entries, measure_scale_pair
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    entry = _checked_in_entries()["py:routes/musicbrainz_corrections_asgi.py#save_move_target"]

    def run(album_count: int) -> OperationCounts:
        root = tmp_path / f"scale-{album_count}"
        for number in range(album_count):
            (root / f"Album {number:05d}").mkdir(parents=True)
        monkeypatch.setattr("music_app.services.library_roots.get_library_roots",
                            lambda _config: [{"id": "main", "path": str(root)}])
        client = app(mover(), Corrections())
        body = {"album_key": "lumor", "local_track_id": 41, "parent_path": str(root / "Album 00007"),
                "folder_name": "2019 - Various Artists - Northern Tales", "folder_name_custom": False}

        def save():
            status, payload = request(client, "PUT", "/api/musicbrainz/corrections/move-target", json_body=body)
            assert (status, payload["saved"]) == (200, True)

        save()
        counts = OperationCounts()
        with count_filesystem_and_media(monkeypatch, counts):
            save()
        return counts

    measure_scale_pair(interaction_id=entry["id"], small=entry["cardinalities"]["small"],
                       large=entry["cardinalities"]["production"], budgets=entry["budgets"],
                       growth=(entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]), run=run)


def test_the_edits_queue_says_how_far_a_refresh_of_every_compared_album_is():
    corrections = Corrections()
    shown = corrections.edits_queue_sections
    corrections.edits_queue_sections = lambda **kwargs: {**shown(**kwargs),
                                                        "refreshing": {"checked": 3, "total": 9, "run_id": 4}}

    status, queue = request(app(corrections=corrections), "GET", "/api/musicbrainz/corrections/edits?section=all")

    assert status == 200 and queue["refreshing"] == {"checked": 3, "total": 9}
    assert request(app(), "GET", "/api/musicbrainz/corrections/edits?section=all")[1]["refreshing"] is None


# -- An album in one file: its split and the CUE sheet the app wrote ------------------------------------------------

SPLIT = {"album_key": "harbor", "field": "split", "disc_number": 0, "track_number": 0,
         "current_value": "Harbor Lights.mp3", "proposed_value": "3"}


def test_clear_applied_clears_the_queues_applied_rows_as_the_library_owner():
    corrections = Corrections()
    status, payload = request(app(corrections=corrections), "POST", "/api/musicbrainz/corrections/clear-applied")
    assert (status, payload) == (200, {"cleared": 5})
    [(name, kwargs)] = corrections.calls
    assert name == "clear_applied" and kwargs["actor_account_id"] is not None


def test_approving_a_split_needs_the_move_capability_and_nothing_is_decided_without_it():
    corrections = Corrections()
    status, _payload = request(app(owner(), corrections), "POST", "/api/musicbrainz/corrections/rows/approve",
                               json_body={"section": "review", "rows": [SPLIT]})
    assert status == 403 and corrections.calls == []

    status, payload = request(app(mover(), corrections), "POST", "/api/musicbrainz/corrections/rows/approve",
                              json_body={"section": "review", "rows": [SPLIT]})
    assert (status, payload) == (200, {"decided": 2})
    # Undoing a waiting split moves no file: a reviewer may.
    status, _payload = request(app(owner(), corrections), "POST", "/api/musicbrainz/corrections/rows/undo",
                               json_body={"section": "review", "rows": [SPLIT]})
    assert status == 200


@pytest.mark.parametrize("field", ["cue", "cue_replace"])
def test_redoing_a_cue_sheet_needs_the_write_files_capability_and_lets_the_writer_try_it_again(field):
    corrections = Corrections()
    body = {"section": "applied", "rows": [{**SPLIT, "field": field, "current_value": "Harbor Lights.flac"}]}
    path = "/api/musicbrainz/corrections/rows/redo"
    assert request(app(owner(), corrections), "POST", path, json_body=body)[0] == 403 and corrections.calls == []

    asked = []
    built = app(actor_with("library.problems.read", "library.metadata_matches.review", "library.files.edit_tags",
                           "capability.admin"), corrections)
    built.state.musicbrainz_corrections_writer = SimpleNamespace(retry_sheets=asked.append)
    assert request(built, "POST", path, json_body=body)[0] == 200
    assert asked == [[SPLIT["album_key"]]]


@pytest.mark.parametrize("field", ["cue", "cue_replace"])
def test_approving_a_cue_sheet_needs_the_write_files_capability(field):
    corrections = Corrections()
    row = {**SPLIT, "field": field, "current_value": "Harbor Lights.flac"}
    # A reviewer who may not write files (who may move them holds the Owner role, and so may write them).
    status, _payload = request(app(owner(), corrections), "POST", "/api/musicbrainz/corrections/rows/approve",
                               json_body={"section": "review", "rows": [row]})
    assert status == 403 and corrections.calls == []

    writer = actor_with("library.problems.read", "library.metadata_matches.review", "library.files.edit_tags",
                        "capability.admin")
    status, _payload = request(app(writer, corrections), "POST", "/api/musicbrainz/corrections/rows/approve",
                               json_body={"section": "review", "rows": [row]})
    assert status == 200


def test_the_convert_dialog_reads_the_new_files_of_that_album_alone():
    corrections = Corrections()
    status, payload = request(app(corrections=corrections), "GET",
                              "/api/musicbrainz/corrections/convert-plan?album_key=tide")
    assert status == 200
    assert payload["files"] == [{"name": "01 - Tide.wv", "new_name": "01 - Tide.flac", "length_seconds": 185}]
    assert corrections.calls == [("conversion_plan", {"album_key": "tide"})]
    status, _payload = request(app(corrections=corrections), "GET",
                               "/api/musicbrainz/corrections/convert-plan?album_key=lumor")
    assert status == 404
    status, _payload = request(app(corrections=corrections), "GET",
                               "/api/musicbrainz/corrections/convert-plan?album_key=%20")
    assert status == 400


def test_the_split_dialog_reads_the_new_files_of_that_album_alone():
    corrections = Corrections()
    status, payload = request(app(corrections=corrections), "GET",
                              "/api/musicbrainz/corrections/split-plan?album_key=harbor")
    assert status == 200
    assert payload == {"file_name": "Harbor Lights.mp3", "parts": [{"name": "01 - Harbor Gate.mp3", "length_seconds": 185}]}
    assert corrections.calls == [("split_plan", {"album_key": "harbor", "part": 0})]
    status, _payload = request(app(corrections=corrections), "GET", "/api/musicbrainz/corrections/split-plan?album_key=lumor")
    assert status == 404
    # Of an album held as several files, the one file its row names.
    request(app(corrections=corrections), "GET", "/api/musicbrainz/corrections/split-plan?album_key=harbor&part=2")
    assert corrections.calls[-1] == ("split_plan", {"album_key": "harbor", "part": 2})
    for part in ("-1", "501", "x"):
        status, _payload = request(app(corrections=corrections), "GET",
                                   f"/api/musicbrainz/corrections/split-plan?album_key=harbor&part={part}")
        assert status in (400, 422)


def _undo_app(monkeypatch, *, enabled=True, reason=None):
    undone = []
    monkeypatch.setattr("music_app.routes.musicbrainz_corrections_asgi._undo_written_cue",
                        lambda config, album_key, actor, part=0, file=None: undone.append((album_key, actor, part, file))
                        or reason)
    # On the web, writing files takes the administrator capability besides Edit tags (capability presets).
    built = app(actor_with("library.problems.read", "library.metadata_matches.review", "library.files.edit_tags",
                           "capability.admin"))
    built.state.config["ALBUM_HAVEN_MB_FILE_WRITES_ENABLED"] = enabled
    return built, undone


class _HistoryUndo:
    """Stands in for the Log History Undo: what each request asked for, and its answer."""

    calls: list = []
    answer: dict = {"undone": True}

    def __init__(self, config, **options):
        self.options = options

    def assess(self, undo_ref):
        _HistoryUndo.calls.append(("assess", undo_ref))
        return {"state": "ready", "questions": [], "token": "0" * 64}

    async def undo(self, undo_ref, *, actor_account_id, confirm=None, rows=None, held=False):
        _HistoryUndo.calls.append(("undo", undo_ref, actor_account_id, confirm,
                                   "write_tags" in self.options and self.options["write_tags"] is not None,
                                   *([rows, held] if rows is not None else [])))
        return _HistoryUndo.answer


def _history_app(monkeypatch, *actions, enabled=True, answer=None):
    monkeypatch.setattr("music_app.routes.musicbrainz_corrections_asgi.HistoryUndo", _HistoryUndo)
    monkeypatch.setattr(_HistoryUndo, "calls", [])
    monkeypatch.setattr(_HistoryUndo, "answer", answer or {"undone": True})
    built = app(actor_with("library.problems.read", "library.metadata_matches.review", *actions))
    built.state.config["ALBUM_HAVEN_MB_FILE_WRITES_ENABLED"] = enabled
    return built


def test_undo_from_log_history_runs_for_the_session_actor_with_its_answer_to_a_question(monkeypatch):
    built = _history_app(monkeypatch, "library.files.edit_tags", "capability.admin")
    token = "a" * 64
    status, payload = request(built, "POST", "/api/musicbrainz/corrections/history/undo",
                              json_body={"undo_ref": "tags:12", "confirm": token})
    assert (status, payload) == (200, {"undone": True})
    assert _HistoryUndo.calls == [("undo", "tags:12", 7, token, False)]


@pytest.mark.parametrize("held", [False, True])
def test_the_queue_undoes_only_the_picked_rows_of_a_tag_write(monkeypatch, held):
    built = _history_app(monkeypatch, "library.files.edit_tags", "capability.admin")
    assert request(built, "POST", "/api/musicbrainz/corrections/history/undo",
                   json_body={"undo_ref": "tags:12", "rows": [PICKED], "held": held}) == (200, {"undone": True})
    assert _HistoryUndo.calls == [("undo", "tags:12", 7, None, False, [PICKED], held)]


@pytest.mark.parametrize("body", [
    {"undo_ref": "tags:12", "held": True},  # A whole write has the plain Undo alone.
    {"undo_ref": "tags:12", "rows": []},
    {"undo_ref": "tags:12", "rows": [PICKED], "held": "yes"},
    {"undo_ref": "steps:4", "rows": [PICKED]},
])
def test_an_undo_of_picked_rows_that_names_none_or_another_kind_of_write_is_refused(monkeypatch, body):
    built = _history_app(monkeypatch, "library.files.edit_tags", "library.files.move", "capability.admin")
    status, _payload = request(built, "POST", "/api/musicbrainz/corrections/history/undo", json_body=body)
    assert status == 400 and _HistoryUndo.calls == []


class _WriteRuns:
    """Stands in for the stored write runs: a run is ready, then going back once asked for."""

    asked: list = []
    shown_as: dict = {}

    def __init__(self, config):
        pass

    def shown(self, run_id):
        if run_id != 77:
            return None
        return {"state": "undoing", "done": 0, "total": 345} if self.asked else dict(self.shown_as)

    def ask_undo(self, run_id, *, account_id, now):
        self.asked.append((run_id, account_id))


def _run_app(monkeypatch, *actions, moves=False, enabled=True, waits=None):
    built = _history_app(monkeypatch, *actions, enabled=enabled)
    monkeypatch.setattr("music_app.routes.musicbrainz_corrections_asgi.MusicBrainzWriteRuns", _WriteRuns)
    monkeypatch.setattr(_WriteRuns, "asked", [])
    monkeypatch.setattr(_WriteRuns, "shown_as", {"state": "ready", "questions": [], "moves": moves})
    woken = []
    built.state.musicbrainz_corrections_writer = SimpleNamespace(request_run_undo=lambda: woken.append(True),
                                                                 undo_waits=lambda: waits)
    return built, woken


def test_a_whole_write_is_asked_to_go_back_once_and_the_writer_does_it(monkeypatch):
    built, woken = _run_app(monkeypatch, "library.files.edit_tags", "capability.admin")
    path = "/api/musicbrainz/corrections/history/undo"
    assert request(built, "GET", f"{path}?undo_ref=run:77") == (200, {"state": "ready", "questions": []})
    going = {"state": "undoing", "done": 0, "total": 345}
    assert request(built, "POST", path, json_body={"undo_ref": "run:77"}) == (200, going)
    assert request(built, "POST", path, json_body={"undo_ref": "run:77"}) == (200, going), "a second press"
    assert _WriteRuns.asked == [(77, 7)] and woken == [True]
    assert _HistoryUndo.calls == [], "nothing is undone in the request"


def test_a_whole_write_that_stands_still_on_its_way_back_says_why(monkeypatch):
    built, _woken = _run_app(monkeypatch, "library.files.edit_tags", "capability.admin", waits="Files are being written.")
    path = "/api/musicbrainz/corrections/history/undo"
    assert "waits" not in request(built, "GET", f"{path}?undo_ref=run:77")[1]
    going = {"state": "undoing", "done": 0, "total": 345, "waits": "Files are being written."}
    assert request(built, "POST", path, json_body={"undo_ref": "run:77"}) == (200, going)
    built.state.config["ALBUM_HAVEN_MB_FILE_WRITES_ENABLED"] = False
    assert request(built, "GET", f"{path}?undo_ref=run:77") == (200, going), "told, not refused, once asked for"


def test_a_whole_write_is_not_undone_without_its_rights_or_its_record(monkeypatch):
    from music_app.routes.musicbrainz_corrections_writer_asgi import WRITES_OFF

    path = "/api/musicbrainz/corrections/history/undo"
    for actions, options, run, reason in (
            (("library.files.edit_tags", "capability.admin"), {"moves": True}, 77, "Moving files is not allowed here."),
            (("library.files.edit_tags", "capability.admin"), {"enabled": False}, 77, WRITES_OFF),
            (("library.files.edit_tags", "capability.admin"), {}, 78,
             "This write is no longer recorded, so it cannot be undone.")):
        built, woken = _run_app(monkeypatch, *actions, **options)
        assert request(built, "GET", f"{path}?undo_ref=run:{run}") == (200, {"state": "refused", "reason": reason})
        status, payload = request(built, "POST", path, json_body={"undo_ref": f"run:{run}"})
        assert (status, payload["detail"]) == (409, reason)
        assert _WriteRuns.asked == [] and woken == []
    for body in ({"undo_ref": "run:77", "held": True}, {"undo_ref": "run:77", "rows": [PICKED]},
                 {"undo_ref": "run:77", "confirm": "a" * 64}, {"undo_ref": "run:x"}):
        assert request(built, "POST", path, json_body=body)[0] == 400


def test_undo_from_log_history_asks_and_refuses_with_its_reason(monkeypatch):
    ask = {"ask": {"questions": [{"label": "Title", "message": "Title was changed to 'X' after this. Put back 'Y'?"}],
                   "token": "b" * 64}}
    built = _history_app(monkeypatch, "library.files.edit_tags", "capability.admin", answer=ask)
    assert request(built, "POST", "/api/musicbrainz/corrections/history/undo",
                   json_body={"undo_ref": "tags:12"}) == (200, ask)
    built = _history_app(monkeypatch, "library.files.edit_tags", "capability.admin",
                         answer={"refused": "01.flac is no longer in the library, so no tags were put back."})
    status, payload = request(built, "POST", "/api/musicbrainz/corrections/history/undo",
                              json_body={"undo_ref": "tags:12"})
    assert (status, payload["detail"]) == (409, "01.flac is no longer in the library, so no tags were put back.")


@pytest.mark.parametrize("undo_ref,actions,reason", [
    ("steps:4", ("library.files.edit_tags", "capability.admin"), "Moving files is not allowed here."),
    ("tags:12", ("library.files.move", "capability.admin"), "Writing files is not allowed here."),
    ("cue_sheet:3", ("library.files.move", "capability.admin"), "Writing files is not allowed here."),
])
def test_undo_from_log_history_takes_the_capability_of_the_write_it_undoes(monkeypatch, undo_ref, actions, reason):
    built = _history_app(monkeypatch, *actions)
    status, payload = request(built, "POST", "/api/musicbrainz/corrections/history/undo",
                              json_body={"undo_ref": undo_ref})
    assert (status, payload["detail"]) == (409, reason) and _HistoryUndo.calls == []
    status, payload = request(built, "GET", f"/api/musicbrainz/corrections/history/undo?undo_ref={undo_ref}")
    assert (status, payload) == (200, {"state": "refused", "reason": reason})


def test_undo_from_log_history_is_refused_while_writing_to_files_is_off(monkeypatch):
    built = _history_app(monkeypatch, "library.files.edit_tags", "capability.admin", enabled=False)
    status, payload = request(built, "POST", "/api/musicbrainz/corrections/history/undo",
                              json_body={"undo_ref": "tags:12"})
    assert (status, payload["detail"]) == (409, "Writing to files is turned off on this server.")


def test_a_bonus_join_undo_writes_no_file_so_it_runs_with_writing_off_and_without_file_capabilities(monkeypatch):
    built = _history_app(monkeypatch, enabled=False)
    status, payload = request(built, "POST", "/api/musicbrainz/corrections/history/undo",
                              json_body={"undo_ref": "bonus_join:7"})
    assert (status, payload) == (200, {"undone": True})
    assert _HistoryUndo.calls == [("undo", "bonus_join:7", 7, None, False)]


def test_an_entrys_undo_is_read_on_select(monkeypatch):
    built = _history_app(monkeypatch, "library.files.edit_tags", "capability.admin")
    status, payload = request(built, "GET", "/api/musicbrainz/corrections/history/undo?undo_ref=tags:12")
    assert (status, payload) == (200, {"state": "ready", "questions": [], "token": "0" * 64})
    assert _HistoryUndo.calls == [("assess", "tags:12")]


@pytest.mark.parametrize("body", [{}, {"undo_ref": "split:4"}, {"undo_ref": "tags:12", "confirm": "short"},
                                  {"undo_ref": "tags:12", "path": "X:/a.flac"}, {"undo_ref": 12}])
def test_an_invalid_undo_from_log_history_is_refused_and_nothing_runs(monkeypatch, body):
    built = _history_app(monkeypatch, "library.files.edit_tags", "capability.admin")
    status, _payload = request(built, "POST", "/api/musicbrainz/corrections/history/undo", json_body=body)
    assert status == 400 and _HistoryUndo.calls == []


def test_undo_of_a_written_cue_sheet_removes_it_for_the_session_actor(monkeypatch):
    built, undone = _undo_app(monkeypatch)
    status, payload = request(built, "POST", "/api/musicbrainz/corrections/written-cue/undo",
                              json_body={"album_key": "harbor"})
    assert (status, payload) == (200, {"undone": True})
    assert undone == [("harbor", 7, 0, None)]
    # Of an album held as several files, the sheet of the file its row names.
    request(built, "POST", "/api/musicbrainz/corrections/written-cue/undo",
            json_body={"album_key": "harbor", "part": 2, "file": "Side B.mp3"})
    assert undone[-1] == ("harbor", 7, 2, "Side B.mp3")


def test_a_cue_sheet_changed_since_it_was_written_is_kept_and_the_reason_returned(monkeypatch):
    built, _undone = _undo_app(monkeypatch, reason="The CUE sheet was changed since it was written, so it was kept.")
    status, payload = request(built, "POST", "/api/musicbrainz/corrections/written-cue/undo",
                              json_body={"album_key": "harbor"})
    assert status == 409
    assert payload["detail"] == "The CUE sheet was changed since it was written, so it was kept."


@pytest.mark.parametrize("body", [{}, {"album_key": ""}, {"album_key": 3}, {"album_key": "harbor", "path": "X:/a.cue"},
                                  {"album_key": "harbor", "part": "2"}, {"album_key": "harbor", "part": -1},
                                  {"album_key": "harbor", "part": True}, {"album_key": "harbor", "part": 501},
                                  {"album_key": "harbor", "file": ""}, {"album_key": "harbor", "file": 3},
                                  {"album_key": "harbor", "file": "a\x00b"}])
def test_undo_names_one_album_and_nothing_else(monkeypatch, body):
    built, undone = _undo_app(monkeypatch)
    status, _payload = request(built, "POST", "/api/musicbrainz/corrections/written-cue/undo", json_body=body)
    assert status == 400 and undone == []


def test_with_file_writes_off_no_cue_sheet_is_removed(monkeypatch):
    built, undone = _undo_app(monkeypatch, enabled=False)
    status, _payload = request(built, "POST", "/api/musicbrainz/corrections/written-cue/undo",
                               json_body={"album_key": "harbor"})
    assert status == 409 and undone == []


def test_a_failed_request_logs_its_errors_class_and_place_and_never_its_words(caplog):
    class Refused(RuntimeError):
        sqlstate = "57014"

    class Failing:
        def edits_queue_page(self, **_kwargs):
            raise Refused("select secret_title from library.local_albums")

    with caplog.at_level(logging.WARNING):
        status, body = request(app(corrections=Failing()), "GET",
                               "/api/musicbrainz/corrections/edits/case?section=review")
    assert (status, body["detail"]) == (503, "MusicBrainz corrections are unavailable.")
    [line] = [record.getMessage() for record in caplog.records if "failed safely" in record.getMessage()]
    assert re.fullmatch(r"MusicBrainz correction request failed safely: Refused \(57014\) at "
                        r"[\w.]*test_musicbrainz_corrections_asgi:\d+, from music_app\.routes\.musicbrainz_corrections_asgi:\d+"
                        r" in edits_queue_page\.", line), line
    assert "secret_title" not in caplog.text



@pytest.mark.parametrize("row", [
    {"album_key": "harbor", "field": "folder", "disc_number": 0, "track_number": 0,
     "current_value": "Harbour Nights", "proposed_value": "2002 - Glass Harbour/CD2"},
    {"album_key": "harbor", "field": "folder", "disc_number": 0, "track_number": 0,
     "current_value": "Harbour extra", "proposed_value": "Harbour"},
    {"album_key": "harbor", "field": "folder", "disc_number": 1, "track_number": 7,
     "current_value": "shared", "proposed_value": "1:7"},
    {"album_key": "harbor", "field": "bonus_disc", "disc_number": 0, "track_number": 0,
     "current_value": "", "proposed_value": "Harbour Nights"}])
def test_approving_a_row_that_moves_files_needs_the_move_capability_and_nothing_is_decided_without_it(row):
    corrections = Corrections()
    status, payload = request(app(owner(), corrections), "POST", "/api/musicbrainz/corrections/rows/approve",
                              json_body={"section": "review", "rows": [row]})
    assert status == 403 and corrections.calls == []
    assert "Moving files is not allowed here." in str(payload)

    status, _payload = request(app(mover(), corrections), "POST", "/api/musicbrainz/corrections/rows/approve",
                               json_body={"section": "review", "rows": [row]})
    assert status == 200
    # Taking an approval back moves no file: a reviewer may.
    status, _payload = request(app(owner(), corrections), "POST", "/api/musicbrainz/corrections/rows/undo",
                               json_body={"section": "review", "rows": [row]})
    assert status == 200


@pytest.mark.parametrize("action,passes", [("approve", True), ("unapprove", False), ("undo", False)])
def test_approve_all_where_moving_files_is_not_allowed_still_runs_and_passes_the_changes_that_move_files(action, passes):
    corrections = Corrections()
    status, _payload = request(app(owner(), corrections), "POST", f"/api/musicbrainz/corrections/rows/{action}",
                               json_body={"all": True, "section": "review"})
    assert status == 202, "the rest of the section is decided as before"
    [(_name, kwargs)] = corrections.calls
    assert ("may_move_files" in kwargs, kwargs.get("may_move_files", True)) == (passes, not passes)


def test_a_run_started_without_the_right_to_move_files_never_approves_a_folder_row_or_a_bonus_disc():
    from music_app.services.musicbrainz_correction_decision_runs import _passed_by

    alone = ["one_file_cue", "one_file_split", "files_convert"]
    assert _passed_by("approve") == alone and _passed_by("unapprove", True) == alone
    assert _passed_by("approve", True) == [*alone, "album_folder", "release_folder", "bonus_disc_of_album"]
    assert _passed_by("undo", True) == []
