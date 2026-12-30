"""The reference boundary as middleware: what a track path becomes on the way out and back (no database)."""

import asyncio
import json
import threading
from types import SimpleNamespace

import pytest

from music_app.services import cover_reference_boundary
from music_app.services.cover_reference_boundary import CoverReferenceBoundary
from music_app.services.current_actor import ActorState, CurrentActor, LibraryRelationship
from music_app.services.track_songs_postgres import name_local_tracks
from tests.py.asgi_testing import InMemoryCoverReferences, InMemoryTrackReferences

TRACK = r"N:\Music\Invented Band\First Record\01 Opening.flac"
UNSCANNED = r"N:\Music\Invented Band\First Record\02 Unscanned.flac"
ACTOR = CurrentActor(
    state=ActorState.ACTIVE, account_id=7, session_id=7, username_display="listener",
    is_bootstrap_owner=False, current_library_id=1, library_relationships=(LibraryRelationship(1, "member", False),),
)


def boundary(payload, *, seen=None, track_store=None):
    async def route(scope, receive, send):
        if seen is not None:
            message = await receive()
            seen.append((scope["query_string"], json.loads(message.get("body") or b"null")))
        body = json.dumps(payload).encode("utf-8")
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

    store = InMemoryTrackReferences(names_every_track=False) if track_store is None else track_store
    if track_store is None:
        store.add(1, TRACK)
    state = SimpleNamespace(cover_reference_store=InMemoryCoverReferences(), track_reference_store=store)
    return CoverReferenceBoundary(route), SimpleNamespace(state=state), store


def request(middleware, app, path, *, query=b"", body=None):
    sent = []
    scope = {
        "type": "http", "method": "POST" if body is not None else "GET", "path": path, "query_string": query,
        "headers": [(b"content-type", b"application/json")] if body is not None else [],
        "app": app, "state": {"current_actor": ACTOR},
    }
    raw = json.dumps(body).encode("utf-8") if body is not None else b""

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(middleware(scope, receive, send))
    return sent[0]["status"], json.loads(sent[1]["body"])


@pytest.fixture
def may_read_paths(monkeypatch):
    granted = set()

    def allowed_actions(_request, actions):
        return SimpleNamespace(as_payload=lambda: {action: action in granted for action in actions})

    monkeypatch.setattr(cover_reference_boundary, "allowed_actions_for_request", allowed_actions)
    return granted


def test_a_listener_gets_references_and_no_location(may_read_paths):
    middleware, app, store = boundary({
        "tracks": [{"path": TRACK, "key": TRACK}, {"path": UNSCANNED}],
        "display_path": TRACK, "scan_current_path": TRACK, "open_directory_ref": [f"{TRACK}::0"],
    })

    status, payload = request(middleware, app, "/utilities/problematic-files")

    reference = store.reference(TRACK)
    assert status == 200
    assert payload["tracks"][0]["path"] == payload["tracks"][0]["key"] == reference
    assert payload["tracks"][0]["file_name"] == "01 Opening.flac" and "display_path" not in payload["tracks"][0]
    assert payload["tracks"][1] == {"path": None}
    assert (payload["display_path"], payload["scan_current_path"], payload["open_directory_ref"]) == (None, None, None)
    assert "Invented Band" not in json.dumps(payload)


def test_an_owner_who_may_read_paths_sees_locations_on_owner_surfaces_only(may_read_paths):
    may_read_paths.update({"library.paths.read", "library.files.open_location"})
    middleware, app, store = boundary({"tracks": [{"path": TRACK}], "open_directory_ref": [f"{TRACK}::0"]})

    _status, owner_surface = request(middleware, app, "/utilities/problematic-files/detail")
    # Edit Tags opens from album payloads and keeps its folder label for such an owner.
    _status, album = request(middleware, app, "/album-details")
    _status, home = request(middleware, app, "/home-data")

    reference = store.reference(TRACK)
    assert owner_surface["tracks"][0]["path"] == reference and owner_surface["tracks"][0]["display_path"] == TRACK
    assert owner_surface["open_directory_ref"] == [f"{reference}::0"]
    assert album["tracks"][0]["path"] == reference and album["tracks"][0]["display_path"] == TRACK
    assert home["tracks"][0]["path"] == reference and "display_path" not in home["tracks"][0]


def test_album_payloads_carry_no_location_for_an_actor_who_may_not_read_paths(may_read_paths):
    middleware, app, store = boundary({"tracks": [{"path": TRACK}]})

    for route in ("/", "/bootstrap-data", "/view-data", "/album-details"):
        _status, payload = request(middleware, app, route)
        assert payload["tracks"][0]["path"] == store.reference(TRACK) and "display_path" not in payload["tracks"][0]


def test_album_details_name_each_track_by_number_beside_its_reference_and_carry_no_location(may_read_paths):
    """The number opens the track's Song info; ``track_id`` stays the file's reference."""
    album = {"tracks": [{"path": TRACK}, {"path": None, "cue_segment_ref": "cue-2"}, {"path": UNSCANNED}, {"path": ""}]}
    name_local_tracks(album, [{"file_private_path": TRACK, "cue_segment_ref": None, "track_id": 41},
                              {"file_private_path": None, "cue_segment_ref": "cue-2", "track_id": 42},
                              {"file_private_path": None, "cue_segment_ref": None, "track_id": 43}])
    middleware, app, store = boundary(album)

    _status, payload = request(middleware, app, "/album-details")

    file, cue, unknown, nowhere = payload["tracks"]
    assert (file["local_track_id"], file["track_id"], file["path"]) == (41, store.reference(TRACK), store.reference(TRACK))
    assert cue["local_track_id"] == 42
    assert "local_track_id" not in unknown and "local_track_id" not in nowhere
    assert "Invented Band" not in json.dumps(payload)


def test_references_in_a_request_reach_the_route_as_paths(may_read_paths):
    seen = []
    middleware, app, store = boundary({"ok": True}, seen=seen)
    reference = store.reference(TRACK)

    request(middleware, app, "/utilities/edit-tags", query=f"track_path={reference}".encode(),
            body={"updates": {reference: {"title": "Opening"}}, "row_keys": [f"{reference}::title"],
                  "unknown": "TrackReference99999999"})

    query, body = seen[0]
    assert query.decode("ascii") == "track_path=N%3A%5CMusic%5CInvented+Band%5CFirst+Record%5C01+Opening.flac"
    assert body == {"updates": {TRACK: {"title": "Opening"}}, "row_keys": [f"{TRACK}::title"],
                    "unknown": "TrackReference99999999"}


def test_a_store_that_cannot_name_tracks_refuses_the_response_instead_of_leaking_paths(may_read_paths):
    class FailingStore(InMemoryTrackReferences):
        def references_for(self, library_id, paths):
            raise TimeoutError("pool exhausted")

    middleware, app, _store = boundary({"tracks": [{"path": TRACK}]}, track_store=FailingStore())

    status, payload = request(middleware, app, "/view-data")

    assert status == 503 and payload == {"ok": False, "error": "The library is busy. Try again."}


def _scans_by_thread(monkeypatch):
    """Which threads ran the boundary's body scans: each is linear in the body (#484 run 50491869801:
    a 256 ms event-loop stall in `carries_cover_paths` on a 2.9 MB poll answer)."""
    threads = []

    def recorded(scan):
        def run(*args, **kwargs):
            threads.append(threading.get_ident())
            return scan(*args, **kwargs)
        return run

    for name in ("carries_cover_paths", "carries_track_paths", "carries_gated_fields", "carries_cover_references"):
        monkeypatch.setattr(cover_reference_boundary, name, recorded(getattr(cover_reference_boundary, name)))
    inbound_track = cover_reference_boundary._INBOUND_TRACK
    monkeypatch.setattr(cover_reference_boundary, "_INBOUND_TRACK", SimpleNamespace(
        search=recorded(inbound_track.search), sub=inbound_track.sub, finditer=inbound_track.finditer,
    ))
    return threads


def test_a_large_body_is_decoded_scanned_and_rewritten_off_the_event_loop(may_read_paths, monkeypatch):
    seen = []
    filler = "x" * cover_reference_boundary._TIMED_RESPONSE_CHARS
    middleware, app, store = boundary({"tracks": [{"path": TRACK}], "filler": filler}, seen=seen)
    reference = store.reference(TRACK)
    threads = _scans_by_thread(monkeypatch)
    loop_thread = threading.get_ident()  # asyncio.run runs the loop on the calling thread.

    status, payload = request(middleware, app, "/view-data",
                              body={"updates": {reference: {"title": "Opening"}}, "filler": filler})

    assert status == 200 and payload["tracks"][0]["path"] == reference
    assert seen[0][1]["updates"] == {TRACK: {"title": "Opening"}}
    assert threads and loop_thread not in threads


def test_a_small_body_is_still_scanned_inline(may_read_paths, monkeypatch):
    middleware, app, store = boundary({"tracks": [{"path": TRACK}]})
    threads = _scans_by_thread(monkeypatch)

    status, payload = request(middleware, app, "/view-data")

    assert status == 200 and payload["tracks"][0]["path"] == store.reference(TRACK)
    assert threads[0] == threading.get_ident()


@pytest.mark.parametrize(("actor", "limit_name"), [(None, "_MAX_ANONYMOUS_BODY_BYTES"), (ACTOR, "MAX_JSON_BODY_BYTES")])
def test_a_json_body_over_its_limit_stops_being_read_and_reaches_no_route(monkeypatch, actor, limit_name):
    monkeypatch.setattr(cover_reference_boundary, limit_name, 1000, raising=False)
    reached, reads, sent = [], [], []

    async def route(_scope, _receive, _send):
        reached.append(True)

    async def receive():
        reads.append(True)
        return {"type": "http.request", "body": b"x" * 400, "more_body": len(reads) < 10}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "method": "POST", "path": "/login", "query_string": b"",
        "headers": [(b"content-type", b"application/json")],
        "app": SimpleNamespace(state=SimpleNamespace()), "state": {"current_actor": actor},
    }
    asyncio.run(cover_reference_boundary.CoverReferenceBoundary(route)(scope, receive, send))

    assert (reached, len(reads), sent[0]["status"]) == ([], 3, 413)
