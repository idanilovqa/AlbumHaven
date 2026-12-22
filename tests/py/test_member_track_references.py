"""COL-07 on main's track-reference design (owner, 2026-12-02): anyone who may not read library paths
receives none, a track of another library never leaves as a path, and a reference sent back reaches the
server as a path only for the actor's own library (no database: in-memory stores)."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from music_app.services import cover_reference_boundary
from music_app.services.cover_reference_boundary import CoverReferenceBoundary
from music_app.services.current_actor import ActorState, CurrentActor, LibraryRelationship
from tests.py.asgi_testing import InMemoryCoverReferences, InMemoryTrackReferences

OWN_TRACK = r"C:\Music\Owner\Album\01 Song.FLAC"
OTHER_LIBRARY_TRACK = r"C:\Other\Library\track.flac"
MEMBER = CurrentActor(
    state=ActorState.ACTIVE, account_id=7, session_id=7, username_display="member",
    is_bootstrap_owner=False, current_library_id=1, library_relationships=(LibraryRelationship(1, "member", False),),
)


@pytest.fixture
def no_path_reading(monkeypatch):
    monkeypatch.setattr(cover_reference_boundary, "allowed_actions_for_request", lambda _request, actions: SimpleNamespace(
        as_payload=lambda: {action: False for action in actions}))


def _boundary(payload, seen):
    async def route(scope, receive, send):
        message = await receive()
        seen.append((scope["query_string"], json.loads(message.get("body") or b"null")))
        body = json.dumps(payload).encode("utf-8")
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

    store = InMemoryTrackReferences(names_every_track=False)
    store.add(1, OWN_TRACK)
    store.add(2, OTHER_LIBRARY_TRACK)
    app = SimpleNamespace(state=SimpleNamespace(cover_reference_store=InMemoryCoverReferences(), track_reference_store=store))
    return CoverReferenceBoundary(route), app, store


def _request(middleware, app, actor, *, body=None, path="/view-data"):
    sent = []
    scope = {
        "type": "http", "method": "POST" if body is not None else "GET", "path": path, "query_string": b"",
        "headers": [(b"content-type", b"application/json")] if body is not None else [],
        "app": app, "state": {"current_actor": actor},
    }
    raw = json.dumps(body).encode("utf-8") if body is not None else b""

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(middleware(scope, receive, send))
    return sent[0]["status"], json.loads(sent[1]["body"])


def test_a_track_of_another_library_never_leaves_as_a_path(no_path_reading):
    middleware, app, store = _boundary({"tracks": [{"path": OWN_TRACK}, {"path": OTHER_LIBRARY_TRACK}]}, [])

    status, payload = _request(middleware, app, MEMBER)

    assert status == 200
    assert payload["tracks"][0]["path"] == store.reference(OWN_TRACK, 1)
    assert payload["tracks"][1]["path"] != OTHER_LIBRARY_TRACK
    assert "Other" not in json.dumps(payload) and "Owner" not in json.dumps(payload)


def test_a_reference_of_another_library_sent_back_never_reaches_the_route_as_its_path(no_path_reading):
    seen = []
    middleware, app, store = _boundary({"ok": True}, seen)
    own, other = store.reference(OWN_TRACK, 1), store.reference(OTHER_LIBRARY_TRACK, 2)

    _request(middleware, app, MEMBER, body={"paths": [own, other]})

    assert seen[0][1] == {"paths": [OWN_TRACK, other]}


def test_an_actor_that_cannot_be_resolved_reads_no_paths(no_path_reading):
    middleware, app, _store = _boundary({"tracks": [{"path": OWN_TRACK}]}, [])

    status, payload = _request(middleware, app, None)

    assert status in {200, 503}
    assert OWN_TRACK not in json.dumps(payload) and "Owner" not in json.dumps(payload)
