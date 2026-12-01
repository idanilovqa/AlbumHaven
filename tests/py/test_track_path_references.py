"""COL-07: anyone who may not read library paths receives opaque track references instead, and any reference
they send back reaches the server as the path it names."""
from __future__ import annotations

import json

import pytest
from starlette.applications import Starlette

from music_app.services import track_path_references as boundary
from music_app.services.track_path_references import (
    TrackPathReferences, publish_track_references, resolve_query_references, resolve_track_references,
)

SECRET = "s" * 40
WINDOWS_TRACK = r"C:\Music\Owner\Album\01 Song.FLAC"
POSIX_TRACK = "/srv/music/Owner/Album/02 Song.mp3"


@pytest.fixture
def references():
    return TrackPathReferences(SECRET)


def test_a_reference_names_one_file_reveals_only_its_extension_and_cannot_be_forged(references):
    reference = references.reference(WINDOWS_TRACK)

    assert reference.startswith("ahtrack1.") and reference.endswith(".flac")
    assert "Music" not in reference and "Owner" not in reference
    assert references.reference(WINDOWS_TRACK) == reference, "every response names the file the same way"
    assert references.path(reference) == WINDOWS_TRACK
    assert TrackPathReferences("t" * 40).path(reference) is None, "another server's key cannot read it"
    forged = reference[:12] + ("A" if reference[12] != "A" else "B") + reference[13:]
    assert references.path(forged) is None
    assert references.path("C:/not/a/reference.mp3") is None
    with pytest.raises(ValueError):
        TrackPathReferences("short")


def test_every_library_path_in_a_payload_leaves_as_its_reference_and_nothing_else_changes(references):
    payload = {
        "artist_groups": [{"albums": [{"tracks": [
            {"path": WINDOWS_TRACK, "key": WINDOWS_TRACK, "track_ref": WINDOWS_TRACK, "title": "Song"},
            {"path": POSIX_TRACK, "title": "Other"},
        ]}]}],
        "library_non_album_tracks": [{"path": "D:/Loose/Interview.mp3"}],
        "open_directory_paths": ["\\\\nas\\share\\Album"],
        "scan_current_path": WINDOWS_TRACK,
        "url": "/static/app.js",
        "link": "https://example.org/x",
        "album_key": "owner|album",
        "note": "C: drive is full",
    }

    published = json.loads(publish_track_references(json.dumps(payload), references, lambda: ("/srv/music",)))

    tracks = published["artist_groups"][0]["albums"][0]["tracks"]
    assert {tracks[0][field] for field in ("path", "key", "track_ref")} == {references.reference(WINDOWS_TRACK)}
    assert tracks[1]["path"] == references.reference(POSIX_TRACK)
    assert published["library_non_album_tracks"][0]["path"] == references.reference("D:/Loose/Interview.mp3")
    assert published["open_directory_paths"] == [references.reference("\\\\nas\\share\\Album")]
    assert published["scan_current_path"] == references.reference(WINDOWS_TRACK)
    for field in ("url", "link", "album_key", "note"):
        assert published[field] == payload[field]
    assert tracks[0]["title"] == "Song"
    text = json.dumps(published)
    assert "Music" not in text and "/srv/" not in text and "nas" not in text


def test_a_posix_path_outside_the_library_roots_and_a_page_without_paths_are_left_alone(references):
    text = json.dumps({"path": "/static/js/app.js", "other": "/srv/elsewhere/a.mp3"})
    assert publish_track_references(text, references, lambda: ("/srv/music",)) == text


def test_a_bootstrap_payload_inside_html_is_published_too(references):
    html = '<div class="x"></div><script>window.boot = {"path": "C:\\\\Music\\\\A\\\\01.mp3"};</script>'
    published = publish_track_references(html, references, lambda: ())
    assert "Music" not in published
    assert references.reference("C:\\Music\\A\\01.mp3") in published
    assert '<div class="x"></div>' in published


def test_references_sent_back_reach_the_server_as_paths(references):
    reference = references.reference(WINDOWS_TRACK)
    body = json.dumps({"track": {"path": reference}, "paths": [reference, "x"], "other": "ahtrack1.forged"})

    resolved = json.loads(resolve_track_references(body, references))

    assert resolved == {"track": {"path": WINDOWS_TRACK}, "paths": [WINDOWS_TRACK, "x"], "other": "ahtrack1.forged"}
    query = resolve_query_references(f"path={reference}&size=480".encode(), references)
    assert dict(__import__("urllib.parse").parse.parse_qsl(query.decode())) == {"path": WINDOWS_TRACK, "size": "480"}
    assert resolve_query_references(b"q=plain", references) == b"q=plain"


class _State:
    pass


def _boundary(monkeypatch, *, reads_paths, response_body=b"", content_type=b"application/json"):
    """The boundary around a raw ASGI app that records what reached it and answers ``response_body``."""
    seen = {}

    async def inner(scope, receive, send):
        seen["query"] = scope.get("query_string")
        if scope["type"] == "websocket":
            seen["frame"] = (await receive())["text"]
            return
        message = await receive()
        seen["body"] = message.get("body", b"")
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", content_type), (b"content-length", str(len(response_body)).encode())]})
        await send({"type": "http.response.body", "body": response_body, "more_body": False})

    app = _State()
    app.state = _State()
    app.state.auth_policy_config = {"hmac": {"secret": SECRET, "key_version": 1}}

    async def decide(_scope):
        return reads_paths

    monkeypatch.setattr(boundary, "_reads_paths", decide)
    return boundary.TrackPathReferenceBoundary(inner), app, seen


def _run(middleware, scope, incoming):
    import asyncio

    sent = []
    pending = list(incoming)

    async def receive():
        return pending.pop(0) if pending else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    asyncio.run(middleware(scope, receive, send))
    return b"".join(message.get("body", b"") for message in sent if message["type"] == "http.response.body")


def _http(app, method="GET", query=b"", content_type=b"application/json"):
    return {"type": "http", "app": app, "method": method, "path": "/", "query_string": query,
            "headers": [(b"content-type", content_type)]}


def test_a_member_receives_references_and_everything_they_send_back_resolves(monkeypatch, references):
    reference = references.reference(WINDOWS_TRACK)
    payload = json.dumps({"tracks": [{"path": WINDOWS_TRACK, "title": "Song"}]}).encode()
    middleware, app, seen = _boundary(monkeypatch, reads_paths=False, response_body=payload)

    received = json.loads(_run(middleware, _http(app, query=f"path={reference}".encode()), [
        {"type": "http.request", "body": b"", "more_body": False}]))
    assert received == {"tracks": [{"path": reference, "title": "Song"}]}
    assert "path=C%3A" in seen["query"].decode()

    _run(middleware, _http(app, "POST"), [
        {"type": "http.request", "body": json.dumps({"path": reference, "seconds": 30}).encode(), "more_body": False}])
    assert json.loads(seen["body"]) == {"path": WINDOWS_TRACK, "seconds": 30}

    _run(middleware, {"type": "websocket", "app": app, "path": "/playback/pcm", "query_string": b"", "headers": []}, [
        {"type": "websocket.receive", "text": json.dumps({"type": "open", "path": reference})}])
    assert json.loads(seen["frame"]) == {"type": "open", "path": WINDOWS_TRACK}


def test_a_member_page_carries_no_path_in_its_bootstrap(monkeypatch):
    html = b'<script>boot = {"path": "C:\\\\Music\\\\x.mp3"};</script>'
    middleware, app, _seen = _boundary(monkeypatch, reads_paths=False, response_body=html, content_type=b"text/html")
    assert b"Music" not in _run(middleware, _http(app), [{"type": "http.request", "body": b"", "more_body": False}])


def test_a_path_reader_keeps_receiving_paths(monkeypatch):
    payload = json.dumps({"path": WINDOWS_TRACK}).encode()
    middleware, app, _seen = _boundary(monkeypatch, reads_paths=True, response_body=payload)
    received = _run(middleware, _http(app), [{"type": "http.request", "body": b"", "more_body": False}])
    assert json.loads(received) == {"path": WINDOWS_TRACK}


def test_an_actor_that_cannot_be_resolved_reads_no_paths():
    import asyncio

    app = Starlette()
    scope = {"type": "http", "app": app, "headers": [], "method": "GET", "path": "/", "query_string": b""}
    assert asyncio.run(boundary._reads_paths(scope)) is False


def _websocket(app):
    return {"type": "websocket", "app": app, "path": "/playback/pcm", "query_string": b"", "headers": []}


def test_a_websocket_first_after_start_up_resolves_references_and_warms_the_cache(monkeypatch, references):
    reference = references.reference(WINDOWS_TRACK)
    middleware, app, seen = _boundary(monkeypatch, reads_paths=False, response_body=json.dumps(
        {"path": WINDOWS_TRACK}).encode())
    assert getattr(app.state, "track_path_references", None) is None

    _run(middleware, _websocket(app), [
        {"type": "websocket.receive", "text": json.dumps({"type": "open", "path": reference})}])
    assert json.loads(seen["frame"]) == {"type": "open", "path": WINDOWS_TRACK}
    assert isinstance(app.state.track_path_references, TrackPathReferences)

    received = json.loads(_run(middleware, _http(app), [{"type": "http.request", "body": b"", "more_body": False}]))
    assert received == {"path": reference}


def test_an_http_request_first_after_start_up_publishes_references_and_a_websocket_then_resolves_them(
        monkeypatch, references):
    reference = references.reference(WINDOWS_TRACK)
    middleware, app, seen = _boundary(monkeypatch, reads_paths=False, response_body=json.dumps(
        {"path": WINDOWS_TRACK}).encode())
    assert getattr(app.state, "track_path_references", None) is None

    received = json.loads(_run(middleware, _http(app), [{"type": "http.request", "body": b"", "more_body": False}]))
    assert received == {"path": reference}
    assert isinstance(app.state.track_path_references, TrackPathReferences)

    _run(middleware, _websocket(app), [
        {"type": "websocket.receive", "text": json.dumps({"type": "open", "path": reference})}])
    assert json.loads(seen["frame"]) == {"type": "open", "path": WINDOWS_TRACK}
