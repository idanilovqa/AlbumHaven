"""COL-07: anyone who may not read library paths receives none. A track file of their library leaves as
its track reference (`library.track_references`), and any such reference they send back reaches the
server as the path it names, only for their own library (no database: an in-memory store)."""
from __future__ import annotations

import asyncio
import json
from urllib.parse import parse_qsl

import pytest
from starlette.applications import Starlette
from starlette.requests import Request

from music_app.services import cover_reference_boundary as boundary
from music_app.services.cover_reference_boundary import (
    CoverReferenceBoundary, resolve_member_track_query, resolve_member_track_references, withhold_library_paths,
)
from music_app.services.current_actor import ActorState, CurrentActor, LibraryRelationship
from music_app.services.track_references import member_track_reference, member_track_value
from tests.py.asgi_testing import InMemoryTrackReferences

WINDOWS_TRACK = r"C:\Music\Owner\Album\01 Song.FLAC"
POSIX_TRACK = "/srv/music/Owner/Album/02 Song.mp3"
LOOSE_TRACK = "D:/Loose/Interview.mp3"
ROOTS = ("/srv/music",)


@pytest.fixture
def store():
    tracks = InMemoryTrackReferences()
    tracks.add(1, WINDOWS_TRACK, POSIX_TRACK, LOOSE_TRACK)
    tracks.add(2, r"C:\Other\Library\track.flac")
    return tracks


def member(store, path, library_id=1):
    return member_track_value(store.reference(path, library_id), path)


def test_a_member_value_names_one_track_and_reveals_only_its_extension(store):
    value = member(store, WINDOWS_TRACK)

    assert value.startswith("ahtrack.") and value.endswith(".flac")
    assert "Music" not in value and "Owner" not in value
    assert member_track_reference(value) == store.reference(WINDOWS_TRACK)
    assert member_track_value(store.reference(WINDOWS_TRACK), WINDOWS_TRACK) == value, "every response names it alike"
    assert member_track_value("TrackReference00000001", r"C:\Music\no extension") == "ahtrack.TrackReference00000001"
    for other in ("C:/Music/a.mp3", "ahtrack.short", "ahtrack.TrackReference00000001/..", None, 7):
        assert member_track_reference(other) is None


def test_every_library_path_in_a_member_payload_leaves_as_a_track_reference_or_not_at_all(store):
    payload = {
        "artist_groups": [{"albums": [{"tracks": [
            {"path": WINDOWS_TRACK, "key": WINDOWS_TRACK, "track_ref": WINDOWS_TRACK, "title": "Song"},
            {"path": POSIX_TRACK, "title": "Other"},
        ]}]}],
        "library_non_album_tracks": [{"path": LOOSE_TRACK}],
        "open_directory_paths": ["\\\\nas\\share\\Album", r"C:\Music\Owner\Album"],
        "scan_current_path": WINDOWS_TRACK,
        "url": "/static/app.js",
        "link": "https://example.org/x",
        "album_key": "owner|album",
        "note": "C: drive is full",
    }

    published = json.loads(withhold_library_paths(json.dumps(payload), 1, store.references_for, ROOTS))

    tracks = published["artist_groups"][0]["albums"][0]["tracks"]
    assert {tracks[0][field] for field in ("path", "key", "track_ref")} == {member(store, WINDOWS_TRACK)}
    assert tracks[0]["track_id"] == store.reference(WINDOWS_TRACK), "a member plays by the track id like the owner"
    assert tracks[1] == {"path": member(store, POSIX_TRACK), "track_id": store.reference(POSIX_TRACK), "title": "Other"}
    assert published["library_non_album_tracks"][0]["path"] == member(store, LOOSE_TRACK)
    assert published["open_directory_paths"] == ["", ""], "a folder is no track: it leaves as nothing"
    assert published["scan_current_path"] == member(store, WINDOWS_TRACK)
    for field in ("url", "link", "album_key", "note"):
        assert published[field] == payload[field]
    text = json.dumps(published)
    assert "Music" not in text and "/srv/" not in text and "nas" not in text and "Loose" not in text


def test_another_librarys_track_and_a_path_used_as_a_key_are_withheld_and_the_json_stays_valid(store):
    foreign = r"C:\Other\Library\track.flac"
    text = json.dumps({"by_path": {WINDOWS_TRACK: 1, r"C:\Music\Owner": 2}, "path": foreign})

    published = json.loads(withhold_library_paths(text, 1, store.references_for, ROOTS))

    assert published == {"by_path": {member(store, WINDOWS_TRACK): 1, "": 2}, "path": ""}


def test_a_posix_path_outside_the_library_roots_and_a_text_without_paths_are_left_alone(store):
    text = json.dumps({"path": "/static/js/app.js", "other": "/srv/elsewhere/a.mp3"})
    assert withhold_library_paths(text, 1, store.references_for, ROOTS) is text
    plain = json.dumps({"title": "Song"})
    assert withhold_library_paths(plain, 1, store.references_for, ROOTS) is plain


def test_a_member_bootstrap_page_carries_no_path(store):
    html = ('<div class="x"></div><script>window.boot = {"tracks": [{"path": %s}], "folder": "C:\\\\Music"};'
            '</script>' % json.dumps(WINDOWS_TRACK))

    published = withhold_library_paths(html, 1, store.references_for, ())

    assert "Music" not in published
    assert json.dumps(member(store, WINDOWS_TRACK)) in published
    assert '<div class="x"></div>' in published


def test_without_an_actor_library_or_an_answering_store_every_path_is_withheld(store):
    text = json.dumps({"path": WINDOWS_TRACK, "paths": [POSIX_TRACK]})

    def failing(_library_id, _paths):
        raise RuntimeError("pool timeout")

    for library_id, namer in ((None, store.references_for), (1, failing)):
        assert json.loads(withhold_library_paths(text, library_id, namer, ROOTS)) == {"path": "", "paths": [""]}


def test_member_references_sent_back_reach_the_server_as_paths_of_their_own_library_only(store):
    reference = member(store, WINDOWS_TRACK)
    foreign = member(store, r"C:\Other\Library\track.flac", library_id=2)
    body = json.dumps({"track": {"path": reference}, "paths": [reference, "x"], "other": foreign,
                       "forged": "ahtrack.ForgedReference0000000.mp3"})

    resolved = json.loads(resolve_member_track_references(body, 1, store.paths_for))

    assert resolved == {"track": {"path": WINDOWS_TRACK}, "paths": [WINDOWS_TRACK, "x"], "other": foreign,
                        "forged": "ahtrack.ForgedReference0000000.mp3"}
    assert resolve_member_track_references(body, None, store.paths_for) is body
    query = resolve_member_track_query(f"path={reference}&size=480".encode(), 1, store.paths_for)
    assert dict(parse_qsl(query.decode())) == {"path": WINDOWS_TRACK, "size": "480"}
    assert resolve_member_track_query(f"path={foreign}".encode(), 1, store.paths_for) == f"path={foreign}".encode()
    assert resolve_member_track_query(b"q=plain", 1, store.paths_for) == b"q=plain"


class _State:
    pass


def _actor(role="member"):
    return CurrentActor(state=ActorState.ACTIVE, account_id=41, session_id=73, username_display="Listener",
                        current_library_id=1, library_relationships=(LibraryRelationship(1, role, role == "owner"),))


def _boundary(monkeypatch, store, *, reads_paths, response_body=b"", content_type=b"application/json"):
    """The boundary around a raw ASGI app that records what reached it and answers `response_body`."""
    seen = {}

    async def inner(scope, receive, send):
        seen["query"] = scope.get("query_string")
        seen["body"] = (await receive()).get("body", b"")
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", content_type), (b"content-length", str(len(response_body)).encode())]})
        await send({"type": "http.response.body", "body": response_body, "more_body": False})

    app = _State()
    app.state = _State()
    app.state.track_reference_store = store
    app.state.cover_reference_store = None
    app.state.config = {}
    monkeypatch.setattr(boundary, "_reads_paths", lambda _request: reads_paths)
    monkeypatch.setattr(boundary, "_posix_roots", lambda _config: ROOTS)
    return CoverReferenceBoundary(inner), app, seen


def _run(middleware, app, *, method="GET", query=b"", body=b"", actor=None):
    sent = []
    pending = [{"type": "http.request", "body": body, "more_body": False}]

    async def receive():
        return pending.pop(0) if pending else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "app": app, "method": method, "path": "/", "query_string": query,
             "headers": [(b"content-type", b"application/json")], "state": {"current_actor": actor or _actor()}}
    asyncio.run(middleware(scope, receive, send))
    return b"".join(message.get("body", b"") for message in sent if message["type"] == "http.response.body")


def test_a_member_receives_track_references_and_everything_they_send_back_resolves(monkeypatch, store):
    reference = member(store, WINDOWS_TRACK)
    payload = json.dumps({"tracks": [{"path": WINDOWS_TRACK, "title": "Song"}]}).encode()
    middleware, app, seen = _boundary(monkeypatch, store, reads_paths=False, response_body=payload)

    received = json.loads(_run(middleware, app, query=f"path={reference}".encode()))
    assert received == {"tracks": [{"path": reference, "track_id": store.reference(WINDOWS_TRACK), "title": "Song"}]}
    assert dict(parse_qsl(seen["query"].decode())) == {"path": WINDOWS_TRACK}

    _run(middleware, app, method="POST", body=json.dumps({"path": reference, "seconds": 30}).encode())
    assert json.loads(seen["body"]) == {"path": WINDOWS_TRACK, "seconds": 30}


def test_a_member_page_carries_no_path_in_its_bootstrap(monkeypatch, store):
    html = b'<script>boot = {"path": "C:\\\\Music\\\\x.mp3"};</script>'
    middleware, app, _seen = _boundary(monkeypatch, store, reads_paths=False, response_body=html, content_type=b"text/html")
    assert b"Music" not in _run(middleware, app)


def test_a_path_reader_keeps_receiving_paths_beside_their_track_ids(monkeypatch, store):
    payload = json.dumps({"path": WINDOWS_TRACK, "folder": r"C:\Music\Owner"}).encode()
    middleware, app, _seen = _boundary(monkeypatch, store, reads_paths=True, response_body=payload)

    received = json.loads(_run(middleware, app, actor=_actor("owner")))

    assert received == {"path": WINDOWS_TRACK, "track_id": store.reference(WINDOWS_TRACK), "folder": r"C:\Music\Owner"}


def test_an_actor_that_cannot_be_resolved_reads_no_paths():
    app = Starlette()
    scope = {"type": "http", "app": app, "headers": [], "method": "GET", "path": "/", "query_string": b"", "state": {}}
    assert boundary._reads_paths(Request(scope)) is False


def test_loading_the_boundary_leaves_config_unloaded():
    """app_copy imports the boundary; `config` read at import would fix MUSIC_DIR before E2E harnesses set it."""
    import subprocess
    import sys

    probe = "import sys, music_app.services.app_copy; print('config' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True).stdout.strip() == "False"
